SELECT e.category, count(*) AS loan_count
FROM loans AS l
JOIN equipment AS e ON e.id = l.equipment_id
WHERE l.account_id = $1::integer
GROUP BY e.category;
