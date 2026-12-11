#!/usr/bin/env bash
# One-time GCP setup. Run from your machine: ./infra/setup.sh
# Idempotent: existing resources are skipped. Shares nothing with other VMs in the project
# except the default network (whose open SSH/RDP rules a deny rule below overrides for Piglet).
set -euo pipefail
cd "$(dirname "$0")/.."
# shellcheck disable=SC1091
source infra/config.env

SA_NAME=piglet-vm
SA="${SA_NAME}@${PROJECT}.iam.gserviceaccount.com"
FERNET_SECRET=piglet-fernet-key
PLAID_SECRET=piglet-plaid-secret
GOOGLE_SECRET=piglet-google-client-secret
ANTHROPIC_SECRET=piglet-anthropic-api-key
VAPID_SECRET=piglet-vapid-private-key
RESEND_SECRET=piglet-resend-api-key
IP_NAME=piglet-ip
WEB_TAG=piglet-web
SSH_TAG=piglet-iap-ssh

g() { gcloud --project "$PROJECT" "$@"; }
exists() { "$@" >/dev/null 2>&1; }

echo "==> Enabling APIs"
g services enable compute.googleapis.com secretmanager.googleapis.com iap.googleapis.com osconfig.googleapis.com

echo "==> Service account (no project-level roles)"
exists g iam service-accounts describe "$SA" ||
  g iam service-accounts create "$SA_NAME" --display-name="Piglet VM"

echo "==> Secrets"
if ! exists g secrets describe "$FERNET_SECRET"; then
  # 32 random bytes, urlsafe base64 = a Fernet key. Generated locally, piped straight in.
  # It encrypts Plaid access tokens: never delete it while the database exists.
  python3 -c 'import base64,os;print(base64.urlsafe_b64encode(os.urandom(32)).decode(),end="")' |
    g secrets create "$FERNET_SECRET" --replication-policy=automatic --data-file=-
fi
if ! exists g secrets describe "$VAPID_SECRET"; then
  # Web Push (VAPID) signing key. Generated locally, piped straight in.
  uv run -q python -c 'from piglet.webpush import generate_vapid_key; print(generate_vapid_key(), end="")' |
    g secrets create "$VAPID_SECRET" --replication-policy=automatic --data-file=-
fi
for s in "$PLAID_SECRET" "$GOOGLE_SECRET" "$ANTHROPIC_SECRET" "$RESEND_SECRET"; do
  # Created empty; add values with: read -rs S; printf '%s' "$S" | gcloud secrets versions add <name> --data-file=-
  exists g secrets describe "$s" || g secrets create "$s" --replication-policy=automatic
done
for s in "$FERNET_SECRET" "$PLAID_SECRET" "$GOOGLE_SECRET" "$ANTHROPIC_SECRET" "$VAPID_SECRET" "$RESEND_SECRET"; do
  # Per-secret binding: the VM can read exactly these secrets and nothing else.
  g secrets add-iam-policy-binding "$s" --member="serviceAccount:$SA" \
    --role=roles/secretmanager.secretAccessor --condition=None >/dev/null
done

echo "==> Static IP"
exists g compute addresses describe "$IP_NAME" --region "$REGION" ||
  g compute addresses create "$IP_NAME" --region "$REGION"
IP=$(g compute addresses describe "$IP_NAME" --region "$REGION" --format='value(address)')

echo "==> Firewall"
if [[ "${BEHIND_CLOUDFLARE:-false}" == "true" ]]; then
  # Only Cloudflare's edge may reach the origin; no port 80 (Origin CA cert, no ACME).
  WEB_PORTS=tcp:443
  WEB_SOURCES=$(curl -fsS https://api.cloudflare.com/client/v4/ips |
    python3 -c 'import json,sys;print(",".join(json.load(sys.stdin)["result"]["ipv4_cidrs"]))')
else
  WEB_PORTS=tcp:80,tcp:443
  WEB_SOURCES=0.0.0.0/0
fi
if exists g compute firewall-rules describe piglet-allow-web; then
  g compute firewall-rules update piglet-allow-web --allow="$WEB_PORTS" --source-ranges="$WEB_SOURCES"
else
  g compute firewall-rules create piglet-allow-web --network=default --direction=INGRESS \
    --allow="$WEB_PORTS" --source-ranges="$WEB_SOURCES" --target-tags="$WEB_TAG"
fi
exists g compute firewall-rules describe piglet-allow-iap-ssh ||
  g compute firewall-rules create piglet-allow-iap-ssh --network=default --direction=INGRESS \
    --allow=tcp:22 --source-ranges=35.235.240.0/20 --target-tags="$SSH_TAG" --priority=1000
# The default network usually comes with default-allow-ssh and default-allow-rdp (open to the
# internet, every instance). This deny beats them (lower number = higher priority) and loses to
# the IAP allow above, so SSH only works through IAP.
exists g compute firewall-rules describe piglet-deny-remote-admin ||
  g compute firewall-rules create piglet-deny-remote-admin --network=default --direction=INGRESS \
    --action=DENY --rules=tcp:22,tcp:3389 --source-ranges=0.0.0.0/0 \
    --target-tags="$WEB_TAG,$SSH_TAG" --priority=1100
for rule in default-allow-ssh default-allow-rdp; do
  if exists g compute firewall-rules describe "$rule"; then
    echo "   note: $rule exists in this project (piglet-deny-remote-admin blocks it for Piglet's VM;"
    echo "         delete it if nothing else needs it: gcloud compute firewall-rules delete $rule)"
  fi
done

echo "==> VM"
exists g compute instances describe "$VM_NAME" --zone "$ZONE" ||
  g compute instances create "$VM_NAME" --zone "$ZONE" \
    --machine-type="$MACHINE_TYPE" \
    --image-family="$IMAGE_FAMILY" --image-project=debian-cloud \
    --boot-disk-size="${DISK_SIZE:-20GB}" --boot-disk-type="${DISK_TYPE:-pd-standard}" \
    --address="$IP" \
    --service-account="$SA" --scopes=cloud-platform \
    --shielded-secure-boot --shielded-vtpm --shielded-integrity-monitoring \
    --metadata=enable-oslogin=TRUE,block-project-ssh-keys=TRUE,enable-osconfig=TRUE \
    --tags="$WEB_TAG,$SSH_TAG"

# OS inventory + vulnerability reports (VM Manager; free under 100 VMs). Also for VMs made
# before this line existed.
g compute instances add-metadata "$VM_NAME" --zone "$ZONE" --metadata=enable-osconfig=TRUE >/dev/null

echo "==> Daily disk snapshots (kept 14 days): the database lives on this disk"
# apply-retention-policy: snapshots still expire after 14 days if the disk is deleted (with
# keep-auto-snapshots they would be kept forever, breaking RETENTION.md).
exists g compute resource-policies describe piglet-daily --region "$REGION" ||
  g compute resource-policies create snapshot-schedule piglet-daily --region "$REGION" \
    --daily-schedule --start-time=09:00 --max-retention-days=14 --on-source-disk-delete=apply-retention-policy
DISK=$(g compute instances describe "$VM_NAME" --zone "$ZONE" --format='value(disks[0].source.basename())')
ON_DELETE=$(g compute resource-policies describe piglet-daily --region "$REGION" \
  --format='value(snapshotSchedulePolicy.retentionPolicy.onSourceDiskDelete)')
if [[ "$ON_DELETE" != "APPLY_RETENTION_POLICY" ]]; then
  # A schedule made by an older setup.sh. Resource policies can't be changed in place.
  echo "!! piglet-daily keeps snapshots forever once the disk is deleted ($ON_DELETE). Recreate it:" >&2
  echo "     gcloud compute disks remove-resource-policies $DISK --project $PROJECT --zone $ZONE --resource-policies=piglet-daily" >&2
  echo "     gcloud compute resource-policies delete piglet-daily --project $PROJECT --region $REGION" >&2
  echo "     ./infra/setup.sh" >&2
  echo "   Snapshots the old schedule took then never expire: delete them by hand once the new" >&2
  echo "   schedule has taken 14 (gcloud compute snapshots list --project $PROJECT --filter='sourceDisk~$DISK')." >&2
  exit 1
fi
g compute disks describe "$DISK" --zone "$ZONE" --format='value(resourcePolicies)' | grep -q piglet-daily ||
  g compute disks add-resource-policies "$DISK" --zone "$ZONE" --resource-policies=piglet-daily

cat <<EOF

Done. Static IP: $IP

Next:
  1. DNS: proxied A record  $DOMAIN -> $IP, and a Cloudflare Origin cert in /etc/caddy/certs
     (origin.pem, origin.key) on the VM.
  2. Secret values: $PLAID_SECRET, $GOOGLE_SECRET, $ANTHROPIC_SECRET, and $RESEND_SECRET if
     invites should be emailed (see the comment above).
  3. Google OAuth client: add https://$DOMAIN/app/auth/google/callback as a redirect URI.
  4. ./deploy.sh --bootstrap

Your account needs roles/iap.tunnelResourceAccessor and OS Login
(roles/compute.osAdminLogin) on the project to SSH via IAP.
EOF
