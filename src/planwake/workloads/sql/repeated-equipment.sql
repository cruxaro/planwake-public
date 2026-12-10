SELECT first_loan.id AS first_id, next_loan.id AS next_id, first_loan.equipment_id
FROM loans AS first_loan
JOIN loans AS next_loan
  ON next_loan.account_id = first_loan.account_id
  AND next_loan.equipment_id = first_loan.equipment_id
  AND next_loan.id > first_loan.id
WHERE first_loan.account_id = $1::integer;
