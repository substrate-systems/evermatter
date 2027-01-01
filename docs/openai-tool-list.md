<!-- authority:non-specification -->

# The tool list for ChatGPT and Codex

On Evermatter Cloud, OpenAI's apps get a tool list of their own. Most things that a person asks for in
conversation have a clearly named tool there, such as `find_entity`, `move_page` or `change_sharing`. Some tools
hold a few fixed choices on one subject. The list has no tool that takes the name of an operation.

Every other app on Evermatter Cloud, and every app on a memory that you run yourself, keeps the full list.
That list has two general tools, `inspect_memory` and `manage_memory`, in addition. They carry the operations
that have no tool of their own.

## Which app gets which list

- The server reads the client id of the sign-in. A client id at `chatgpt.com` gets the list for OpenAI's apps.
- If the sign-in carries another id, the name that the app registered with Evermatter Cloud decides: ChatGPT and
  Codex get the list for OpenAI's apps.
- A sign-in at the retired address keeps the full list.
- A memory outside Evermatter Cloud serves the full list to every app.

The address of the memory is the same for all apps, and so is what the memory holds.

## What the list leaves out

A call of an operation that the list leaves out runs nothing. The answer says that this list does not have it, and
where a person can do it. The list leaves these operations out:

- It changes how the memory is set up. The person can do it from another app that is connected to this memory.
  `pack.disable`, `pack.enable`, `pack.export`, `pack.install`, `pack.list`, `pack.preview`,
  `pack.upgrade`, `schema.bind_project`, `schema.census`, `schema.diff`, `schema.history`,
  `schema.infer`, `schema.infer_and_save`, `schema.inspect`, `schema.inventory`, `schema.preview`,
  `schema.preview_binding`, `schema.propose_relation`, `schema.refresh`, `schema.resolve`,
  `schema.resolve_entity_type`, `schema.restore`, `schema.save`, `schema.save_conventions`,
  `schema.save_entity_types`, `schema.save_relations`, `schema.save_roles`, `schema.unbind_project`,
  `schema.validate`, `schema.validate_document`.
- It is upkeep of the whole memory. The person can do it from another app that is connected to this memory.
  `curation.apply`, `curation.apply_compensation`, `curation.preview`, `curation.propose`,
  `curation.propose_compensation`, `curation.relocate`, `curation.resume`, `curation.revert`,
  `curation.status`, `curation.work_item`, `governance.backfill_commit`,
  `governance.backfill_preview`, `maintenance.adopt_local`, `maintenance.audit`,
  `maintenance.backfill_ids`, `maintenance.cancel_job`, `maintenance.capture_metadata`,
  `maintenance.collections`, `maintenance.convert_originals`, `maintenance.cutover`,
  `maintenance.export`, `maintenance.fix`, `maintenance.held_resolve`, `maintenance.job`,
  `maintenance.markdown_originals`, `maintenance.name_drift`, `maintenance.path_variants`,
  `maintenance.reconcile`, `maintenance.rewrite_identity`, `maintenance.rollback_identity`,
  `maintenance.structured_files`, `maintenance.tag_variants`, `maintenance.unit_reference_resolve`,
  `plans.rebaseline`, `records.rebaseline`, `writer.status`.
- The person can do it from another app that is connected to this memory.
  `connections.context`, `connections.graph_context`, `connections.resolve_relation`,
  `connections.suggest_relations`, `files.append`, `files.folders`, `files.overview`,
  `files.revert_reclassification`, `governance.vocabulary_request`, `governance.vocabulary_status`,
  `graph.map`, `imports.acknowledge`, `imports.apply`, `imports.apply_proposal`,
  `imports.compile_selected`, `imports.copy_as_sources`, `imports.finish`, `imports.plan`,
  `imports.propose`, `imports.save_manifest`, `imports.scan`, `imports.select`, `imports.start`,
  `imports.work_item`, `media.attach_readings`, `media.attach_speech`, `media.replicate`,
  `observations.embed`, `observations.insert`, `observations.move`, `plans.validate`,
  `records.create`, `records.deliver_list`, `records.describe`, `records.refresh_source`,
  `records.validate`, `review.advisory_result`, `review.decide_vocabulary`, `review.dispositions`,
  `review.held`, `review.item`, `review.provenance`, `review.question`, `sources.by_url`,
  `sources.compile`.
- Only the apps with Evermatter's own hooks and sign-in steps do it.
  `access.declare`, `access.grant`, `access.revoke`, `episodes.candidates`, `episodes.coverage`,
  `episodes.disposition`, `episodes.input`, `episodes.inspect`, `episodes.material`,
  `episodes.prepare`, `episodes.resume`, `session.close`, `session.open`, `session.rotate`,
  `session.status`.
- Only Evermatter's own services do it.
  `notes.create`, `notes.read`, `notes.set_status`, `notes.supersede`, `sources.erase`,
  `sources.erasure_policy`, `sources.inventory`, `sources.reserve_capture`,
  `sources.settle_capture`.
- Get the original with download_files.
  `media.audio`, `media.image`, `media.preview`, `media.video`.
- Only a memory on the person's own computer does it.
  `faces.delete`, `faces.name`, `faces.set`, `faces.status`, `procedures.approve`,
  `procedures.quarantine`, `procedures.revoke`, `sources.remove`, `videos.find`, `voice_prints.answer`, `web.read`.
- This list does not offer it yet. Read the file with query_data_file, then send its rows to add_records.
  `records.import`.
- This list does not offer it. change_collection keeps an overview.
  `records.save_view`.
- This list does not offer it yet.
  `governance.commit`, `governance.grant_standing`, `governance.propose`,
  `governance.revoke_standing`.
