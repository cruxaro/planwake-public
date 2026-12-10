SELECT r.event_name, count(*) AS event_count
FROM loans AS l
JOIN return_events AS r ON r.loan_id = l.id
WHERE l.account_id = $1::integer
GROUP BY r.event_name;
