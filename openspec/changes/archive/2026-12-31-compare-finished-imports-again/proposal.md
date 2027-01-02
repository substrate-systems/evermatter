## Why

An import that ended before its texts were compared with their committed Source pages recorded saved texts as `source_differs`. The end of an import is final for its run, so its report keeps saying that these texts were left out, and their staged copies keep their space.

## What Changes

- An import that ended with such texts compares each of their staged copies once more with the committed page. It removes the copy that the page holds, counts the text as filed, and corrects the report. A text that its page does not hold keeps its copy and stays `source_differs`.
- The background filer starts the comparison when the cell starts, which each update brings about. A `file` call on the folder does the same, also on a server without the filer.
- The page position of a `file` reply carries `copies_to_compare` while the comparison goes on, so a comparison over several calls is not a stall.

A finished page keeps its phase. A status read and `finish` on it still return the recorded result, with the residual and the consumed count as they are now: the residual of a page counts the earlier pages of its scan too, and any caller can make the comparison.

## Impact

- Affected spec: `adoption-studio`
- Affected code: `adoption_run.py`, `import_filing.py`
