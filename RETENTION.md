# Data retention and disposal policy

This policy sets how long Piglet keeps each kind of data and how it is disposed of. It
supports the [privacy policy](src/piglet/privacy.html) shown to users and the
[security policy](SECURITY.md). Every rule below is enforced in code or infrastructure in
this repository, and the code that enforces it is named. The **operator** (the person
responsible for a deployment) owns this policy.

## Principles

- **Keep only what the app needs, only while it needs it.** Bank data exists to serve the
  people who connected it, so it is kept while the bank is connected and no longer.
- **People control their data.** Disconnecting a bank, leaving a space and deleting an
  account all happen in the app, take effect immediately, and need no request to the operator.
- **Deletion means deletion.** Records are deleted, not hidden or flagged, and the
  database overwrites deleted content (below).
- **Nothing leaves production.** Production data is not copied to laptops, test
  environments or other systems. Development and tests use Plaid's sandbox and made-up data.

## Retention schedule

| Data | Kept | Then |
|---|---|---|
| Plaid access tokens (encrypted) | While the bank is connected | Plaid Item removed (`/item/remove`) and the token deleted when the bank is disconnected, its owner leaves the space, the space is deleted or the account is deleted (`sync.disconnect`, `purge.py`) |
| Accounts, balances, transactions, recurring charges, card and loan terms and card statements (balance and date) | While the bank is connected | Deleted with the bank, as above |
| Savings and pay-down goals measured on the bank's accounts (their targets, starting balances, alerts and the notes about them) | While the bank is connected | Deleted with the bank, in the same transaction (`purge.delete_connections`, `goals.delete`); proposals that named the account are reworded |
| Copies of them: alerts about the bank, and its rows in stored tables, charts and lookups | While the bank is connected | Deleted or taken out of the cards with the bank, in the same transaction (`purge.delete_connections`). Totals over a category or month stay, and so does what people and Piglet wrote in conversations (kept with the conversation, below) |
| Demo spaces (made-up banks and data, a pretend partner, and the conversations people have in them) | Until deleted or reset, or 30 days after their owner last used one | Deleted with everything in them, and the pretend partner's user record, when the owner resets or deletes the demo, deletes their account, or doesn't use it for 30 days (`retention.sweep`, `purge.delete_demo`). "Used" is any request in the demo by its owner (`demo.touch`) |
| Shared conversations, shared memories, piggy banks (budgets), goals on shared accounts, the space's goals that set money aside from the shared accounts and their set-aside history (who set aside or took back what, and when), rules, categories | While the space exists | Deleted when the space is deleted (`purge.delete_space`). Disconnecting a bank in the space's pool leaves these goals (the pool's balance just changes) |
| A person's private goals that set money aside from their own private accounts, and their set-aside history | While they're in the space | Deleted when they leave or are removed, delete their account, or the space is deleted (`purge._delete_member_data`, `goals.delete`) |
| Files attached to messages (photos, PDFs, text files; encrypted on disk beside the database) | With their message: in a shared conversation, until the conversation or the space is deleted; in a private one, while it and its owner are in the space | Deleted with the conversation (`purge.delete_thread`), with a private conversation when its owner leaves, is removed or deletes their account (`purge._delete_member_data`), and with the space (`purge.delete_space`). Files someone attached to a shared conversation stay when they leave or delete their account, like their messages. Disconnecting a bank doesn't touch them. The rows go in the deleting transaction and the files on disk right after it (`attachments.prune`) |
| Files uploaded in the composer but never sent | About an hour | Deleted by `retention.sweep` (`attachments.ORPHAN_SECONDS`), or straight away when removed from the composer. The sweep also deletes any file on disk that no record points at |
| Private conversations and private memories | While their owner is in the space | Deleted when the owner leaves or is removed, or deletes their account. Memories can also be deleted one at a time in the app |
| How a person views the piggy banks (month, week or pay period, per piggy bank) and the order they keep them in on their home | While they're in the space | Deleted when they leave or are removed, delete their account, or the space is deleted (`purge._delete_member_data`, `purge.delete_space`) |
| A person's pay schedule (how often they're paid and one payday), if they tell Piglet | While the account exists | Replaced when they accept a new one; deleted when they delete their account (`purge.delete_account`). Not tied to a space, since paydays don't depend on one |
| Name, email address, photo, Google account id | While the account exists | Deleted when the account is deleted. The user record is anonymized ("Former member") so shared messages keep their place (`purge.delete_account`) |
| Access list entries (email, level, when added, the operator's note) | Until the operator removes them (`piglet-admin access remove`), or that person deletes their account | Deleted (`access.revoke`, `purge.delete_account`). These are operator records, not space data. Removing one signs the person out on their next request unless something else admits them (a space, an invite, `ALLOWED_EMAILS`, open demos); their demo, if any, is not deleted then but swept 30 days after they last used it, as below |
| Passkeys and push notification addresses | Until removed, or the account is deleted | Deleted. Push addresses that the push service reports as gone are deleted automatically (`webpush.py`) |
| Sign-in sessions | 90 days after sign-in | Deleted after they expire (`retention.sweep`). Removing your last passkey deletes your other sessions at once (`passkeys.remove`) |
| Invitations that were never accepted | 90 days after they expire | Deleted (`retention.sweep`). The invited address is stored only on the invitation; its audit event records the invitation's id, not the address (`spaces.invite`) |
| Webhook records, sync history, AI usage counters | 90 days | Deleted (`retention.sweep`) |
| Plaid's webhook verification keys (public keys) | Until 90 days after Plaid says they expired | Deleted (`retention.sweep`) |
| Audit events (who changed what in a space) | While the space exists | Deleted with the space. Email addresses in them are removed when that person deletes their account; invitations are recorded by id, so an invited address isn't kept here |
| Server logs (no bank data, no tokens) | About 4 weeks | Deleted by the system journal, which is set to keep 4 weeks in weekly files (`infra/upkeep-vm.sh`, applied on every deploy) |
| Backups (daily disk snapshots) | 14 days | Deleted automatically by the snapshot schedule, even after the disk itself is deleted (`infra/setup.sh`, `apply-retention-policy`) |

`retention.sweep` runs about once an hour on the server.

## Disposal

- **Database records** are deleted with SQL `DELETE`, and the database runs with
  `secure_delete` on (`db.py`), so deleted content is overwritten rather than left in free
  space in the file.
- **Attached files** are deleted from disk (`attachments.prune`). They were only ever written
  encrypted (Fernet, with the key in Secret Manager), so anything a filesystem leaves behind is
  ciphertext.
- **Bank connections** are also removed at Plaid (`/item/remove`), so Plaid stops sharing
  that bank's data with Piglet. If that call fails, the local token is deleted anyway, so
  Piglet can never use it again.
- **Backups** age out after 14 days, so deleted data is gone from every copy within 14 days.
- **Disks and storage** are Google Cloud persistent disks and snapshots, which Google
  encrypts at rest. When a disk or snapshot is deleted, Google Cloud disposes of it under its
  media sanitization practices.
- **Secrets** that are rotated or no longer needed are destroyed in Secret Manager (all
  versions), not just disabled.

## Third parties

- **Plaid** keeps data under its own policies; removing the Item ends Piglet's access.
- **Anthropic** receives the questions people ask, the files attached to them, and the data
  Piglet looks up to answer them, through its API, in demo spaces too (where the data is made up). Under Anthropic's commercial terms it isn't used for training and is
  kept only for a limited period.
- **Resend** sends invite emails: it receives the invited person's address, the inviter's name
  and the space's name, and keeps sent-email logs under its own retention.

## Requests

People can delete their data themselves in the app. Requests for deletion, a copy of data,
or a correction can also be sent to the contact on the privacy policy, and are completed
within 30 days.

## Legal holds

If the law requires keeping specific data (for example, a court order), the operator keeps
only that data, only as long as required, and records why.

## Review

The operator reviews this policy with the security policy at least quarterly, and whenever
Piglet starts collecting a new kind of data, adds a third party, or changes how long
something is kept. Changes that affect users also update the privacy policy.
