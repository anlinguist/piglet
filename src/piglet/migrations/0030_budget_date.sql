-- A monthly bill paid a few days before the month it's for (its due date fell on a weekend, or
-- autopay runs ahead) counts toward that month: budget_date is the first of it. Derived by
-- recurring.refresh in every sync; NULL means the transaction's own date.
ALTER TABLE transactions ADD COLUMN budget_date TEXT;
