# blood-diff

Fast line diffs, patches and three-way merges for Python, written in [Blood](https://github.com/anomalyco/blood). Unlike `difflib`, it can also apply a patch and merge two edited copies of a text.

```python
import blood_diff

old, new = "one\ntwo\n", "one\n2\n"

patch = blood_diff.unified(old, new, "before", "after")
blood_diff.apply(old, patch) == new

for edit in blood_diff.edits(old, new):
    print(edit.op, edit.a_start, edit.a_len, edit.b_start, edit.b_len)

merged = blood_diff.merge(base, ours, theirs, style="zdiff3")
if merged.conflicts:
    print(merged.text)
```

`apply` raises `PatchError` when a patch doesn't fit, with the patch's line number in `line`.

On 12 changed files from Blood's own repository (51,000 lines), `unified` took 0.4 ms against 25 ms for `difflib.unified_diff` (Apple silicon, Python 3.15).
