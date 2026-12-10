SELECT l.id, l.equipment_id, l.checkout_date
FROM loans AS l
JOIN return_events AS r ON r.loan_id = l.id
WHERE l.account_id = $1::integer;
