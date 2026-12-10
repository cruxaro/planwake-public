SELECT id, checkout_date
FROM loans
WHERE account_id = $1::integer
  AND checkout_date >= $2::date
  AND checkout_date < $3::date;
