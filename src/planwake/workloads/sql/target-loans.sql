SELECT id, equipment_id, checkout_date
FROM loans
WHERE account_id = $1::integer;
