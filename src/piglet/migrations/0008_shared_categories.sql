-- A category can feed several piggy banks (Shopping might be family, Alex's or Sam's
-- spending). A purchase in such a category counts toward the piggy bank someone sorts it into
-- (transactions.piggy_bank_id, sticky like a category) and toward none until then.

CREATE TABLE piggy_bank_categories_new (
    category_id    TEXT NOT NULL REFERENCES categories(id),
    piggy_bank_id  TEXT NOT NULL REFERENCES piggy_banks(id),
    space_id       TEXT NOT NULL REFERENCES spaces(id),
    PRIMARY KEY (category_id, piggy_bank_id)
) STRICT;
INSERT INTO piggy_bank_categories_new (category_id, piggy_bank_id, space_id)
SELECT category_id, piggy_bank_id, space_id FROM piggy_bank_categories;
DROP TABLE piggy_bank_categories;
ALTER TABLE piggy_bank_categories_new RENAME TO piggy_bank_categories;
CREATE INDEX piggy_bank_categories_bank ON piggy_bank_categories(piggy_bank_id);

ALTER TABLE transactions ADD COLUMN piggy_bank_id TEXT REFERENCES piggy_banks(id);
ALTER TABLE transactions ADD COLUMN piggy_bank_sorted_by TEXT REFERENCES users(id);
