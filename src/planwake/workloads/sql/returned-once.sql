SELECT l.id, l.equipment_id, l.checkout_date
FROM loans AS l
WHERE l.account_id = $1::integer
  AND EXISTS (SELECT 1 FROM return_events AS r WHERE r.loan_id = l.id);
