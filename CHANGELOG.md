# Changelog

## 0.2.0 candidate

- Import existing PostgreSQL plans offline, record the query and experimental context, and compare a new snapshot against a pinned review decision.
- Keep a versioned approval history with explicit replacement, bounded storage and a separate record for each CI gate. Keep measured runtime separate from structural policy results.
- Harden the disposable fixture setup and improve the static report's plan evidence and navigation. Existing result comparisons still check row multiplicity.

## 0.1.0

Initial public fixture workbench and static comparison demo.
