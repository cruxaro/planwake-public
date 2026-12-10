SELECT id, deposit, due_date, checked_at
FROM loans
WHERE account_id = $1::integer;
