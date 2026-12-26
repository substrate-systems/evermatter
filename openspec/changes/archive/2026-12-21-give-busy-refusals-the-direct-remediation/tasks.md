## 1. Equal the direct refusal

- [x] 1.1 Give every busy refusal of `record_memory.value_refusal` and `plan_memory.value_refusal` the direct call's remediation, and drop the resend constant. Proof: `test_a_busy_file_plan_update_with_a_field_its_plan_refuses_is_refused_at_the_call_as_a_direct_one_is` in `tests/test_write_intake.py`, red on the previous head.
- [x] 1.2 Refuse a save to a folder path at the call (`collection_refs.unmanifested_path_refusal`, `commands._unknown_collection_title_refusal`). Proof: `test_a_save_to_a_folder_path_is_refused_before_it_queues_as_the_direct_call_refuses_it` and `test_a_save_to_a_folder_path_queues_behind_a_queued_creation_of_a_collection`, the first red before.
- [x] 1.3 Answer `SERVICE_STARTING` from `evermatter intake` while the store's initialization lock is held. Proof: `test_the_intake_list_while_the_service_holds_the_store_initialization_lock_says_to_try_again`, red before.
