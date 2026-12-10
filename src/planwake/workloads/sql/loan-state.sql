SELECT id, is_open, checkout_date
FROM loans
WHERE account_id = $1::integer AND is_open = $2::boolean;
