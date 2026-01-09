## 2024-05-23 - [Jinja2 List Flattening Optimization]
**Learning:** Flattening large lists in Jinja2 using `| sum(start=[])` (e.g., merging polygon points) is extremely inefficient (O(N²) behavior in list extension) and consumes significant memory.
**Action:** Use a `namespace` object and a `for` loop to process items individually instead of creating massive intermediate lists. This reduced processing time by ~10-15% and significantly reduced memory allocation churn.
