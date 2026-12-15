- **Breaking:** The library's 31 single-purpose nodes are replaced by seven that cover the whole Flow
  Production Tracking API in its own terms: `Flow Session` (site and project), `Flow Find` (`sg.find`
  with a filter builder, or the schema), `Flow Create`, `Flow Update` (update, retire, revive),
  `Flow Batch` (`sg.batch`), `Flow Files` (uploads, thumbnails, downloads) and `Flow Report` (an
  offline HTML dashboard). Every write node starts on dry run, writes can be limited to named
  projects with `SHOTGRID_WRITE_PROJECTS`, and seven ready-made workflows ship with the library
  (`Flow - My day`, `Flow - Morning status`, `Flow - Publish a render`, `Flow - Dailies playlist`,
  `Flow - Shot setup`, `Flow - Ask the tracker`, `Flow - Client delivery intake`). Saved workflows
  that use the old nodes, and the three old template workflows, no longer load: rebuild them with
  the new nodes. The same `SHOTGRID_URL`, `SHOTGRID_SCRIPT_NAME` and `SHOTGRID_API_KEY` secrets
  are used. Requires Griptape Nodes 0.115.0 or newer.
