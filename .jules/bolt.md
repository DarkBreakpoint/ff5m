## 2024-05-22 - Jinja2 List Flattening Performance
**Learning:** Flattening lists in Jinja2 using `| sum(start=[])` is an O(N²) operation that causes significant overhead when processing large datasets (like object polygons).
**Action:** Use a `namespace` object and iterate to aggregate values (min/max/sum) directly, avoiding the creation of intermediate flattened lists. Hybrid approach using Python's `min/max` on inner lists is fastest.
