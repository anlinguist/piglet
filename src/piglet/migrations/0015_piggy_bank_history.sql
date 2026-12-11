-- A piggy bank's leftover rule and categories are versioned with its amount: each
-- piggy_bank_amounts row is everything about the piggy bank from effective_from until the next
-- row, so changing the rule or the categories leaves earlier months adding up as they did.
-- category_ids is a JSON array of category ids. piggy_banks.leftover/leftover_to and
-- piggy_bank_categories keep the latest saved values (the categories list reads them); months
-- read these rows.
ALTER TABLE piggy_bank_amounts ADD COLUMN leftover TEXT NOT NULL DEFAULT 'reset'
    CHECK (leftover IN ('reset', 'rollover', 'put_toward'));
ALTER TABLE piggy_bank_amounts ADD COLUMN leftover_to TEXT;
ALTER TABLE piggy_bank_amounts ADD COLUMN category_ids TEXT NOT NULL DEFAULT '[]';

-- Until now the current rule and categories applied to every month, so every version gets them.
UPDATE piggy_bank_amounts SET
    leftover = (SELECT p.leftover FROM piggy_banks p WHERE p.id = piggy_bank_amounts.piggy_bank_id),
    leftover_to = (SELECT p.leftover_to FROM piggy_banks p WHERE p.id = piggy_bank_amounts.piggy_bank_id),
    category_ids = (SELECT json_group_array(pc.category_id) FROM piggy_bank_categories pc
                    WHERE pc.piggy_bank_id = piggy_bank_amounts.piggy_bank_id);

-- An invitation's audit event names the invite, not the address: the address lives only on the
-- invite row, which retention.sweep deletes once it's dead. Older events lose it here.
UPDATE audit_events SET detail_json = json_remove(detail_json, '$.email')
WHERE event = 'invite_created' AND json_valid(detail_json);
