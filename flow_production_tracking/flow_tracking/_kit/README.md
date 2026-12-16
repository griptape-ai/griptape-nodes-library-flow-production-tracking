# \_kit: shared tracker code, vendored

This folder is a copy of the tracker kit: the code that tracker libraries for Griptape Nodes share (the run setting
and write guard, pending records for dry runs, change records and re-run memory, filter checks for the FilterBuilder
widget, dynamic parameters from a tracker schema, and the HTML dashboard behind Flow Report).

Each library carries its own copy, as a private subpackage imported with relative imports, so two libraries in the
same engine never share or clash over one install. Don't edit it here for library-specific behavior: put that in
the library's own modules (for example `flow_tracking/labels.py`). Vendored from kit version 0.1.6.
