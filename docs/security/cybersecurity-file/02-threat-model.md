# 02. STRIDE threat model per trust boundary

Status: DRAFT. Method: for each trust boundary in [01](01-data-flow-and-trust-boundaries.md), one or more threats per
STRIDE category (S spoofing, T tampering, R repudiation, I information disclosure, D denial of service, E elevation of
privilege). Each threat is mapped either to a control that exists in the repository, with a file path and the name of
a test that exercises it, or to an explicit open gap (OG-nn, defined in [04-residual-risk.md](04-residual-risk.md)).
This is a design-review document written by the project, not an independent assessment. No likelihood or impact
scores are given because none were measured.

## How the links are kept honest

`python scripts/security/check_threat_model.py` reads every table below that has `Evidence` and `Status` columns and
checks that each backticked path exists, that each `path::name` test reference names a function that is defined in
that file, that every OG id used is defined in the residual-risk list, that `IMPLEMENTED` rows cite a test, that
`PARTIAL` rows cite a test and an OG id, and that every boundary has at least one row for each of the six STRIDE
letters. `tests/test_threat_model_links.py` runs the checker on this repository and on deliberately broken copies.
The checker proves that a cited test exists. It does not prove that the test is sufficient.

Status values:

| Status | Meaning |
|---|---|
| IMPLEMENTED | A control exists in code or configuration and a named test exercises it. Not independently reviewed. |
| PARTIAL | A control exists and is tested, but the threat is not fully covered; the open gaps say what is missing. |
| OPEN GAP | No control in the repository for this threat. |
| N/A | The threat does not apply here; the reason is in the cell. |

"Planned" controls are not counted as controls: if something is only planned it appears as an open gap.

## TB1. Device and radio link to the broker

| ID | STRIDE | Threat | Control in repo | Evidence | Status |
|---|---|---|---|---|---|
| TB1-S1 | S | A rogue access point or rogue broker presents itself as the broker and collects ECG and MQTT credentials | Firmware pins the broker CA with `setCACert` and never `setInsecure` (source level); broker has a single TLS listener; certificate script keeps `ca.key` out of git | `hardware/AD8232_ESP32_MQTT.ino`; `deploy/mosquitto/gen_certs.sh`; `tests/test_device_auth_broker_config.py::test_single_tls_listener_no_plaintext_no_websockets`; `tests/test_device_auth_broker_config.py::test_gen_certs_script_parses_and_secrets_are_gitignored` | PARTIAL (OG-04, OG-05, OG-06) |
| TB1-S2 | S | A stranger, or device A, connects and publishes as device B | Anonymous access off, per-device MQTT user, ACL lets a device write only its own topic, backend binds topic to `dev` and checks the MAC | `deploy/mosquitto/acl.conf`; `tests/test_device_auth_broker_config.py::test_no_anonymous_access_and_authentication_files_are_configured`; `tests/test_device_auth_broker_config.py::test_acl_devices_write_only_their_own_topic_and_the_backend_only_reads`; `tests/test_device_auth_broker_config.py::test_live_mosquitto_enforces_auth_acl_size_and_tls_floor` | PARTIAL (OG-06) |
| TB1-T | T | A batch is modified in transit or at the broker, or one ADC sample is altered | TLS in transit; HMAC-SHA256 over every measured field (16-byte tag), verified in the backend | `backend/device_auth.py`; `tests/test_device_auth_mac.py::test_known_answer_vector`; `tests/test_device_auth_mac.py::test_tampering_with_any_single_adc_sample_is_rejected`; `tests/test_device_auth_mac.py::test_wrong_key_is_rejected` | PARTIAL (OG-04) |
| TB1-R | R | A device (or its key holder) later denies sending a batch, or a batch cannot be attributed to one device | Per-device keys and per-reason rejection counters give attribution to a key holder | `tests/test_device_auth_check.py::test_unknown_and_disabled_devices_have_distinct_reasons`; `tests/test_device_auth_check.py::test_counters_are_plain_dicts_by_reason` | PARTIAL (OG-09, OG-10) |
| TB1-I | I | ECG is read from Wi-Fi or LAN traffic | TLS-only listener (no plaintext, no websockets), TLS floor checked against a live broker; backend refuses a public broker | `deploy/mosquitto/mosquitto.conf`; `tests/test_device_auth_broker_config.py::test_single_tls_listener_no_plaintext_no_websockets`; `tests/test_api_and_transport.py::test_public_mqtt_broker_is_refused` | PARTIAL (OG-04, OG-06) |
| TB1-D | D | Flood, oversize packets, many connections, or Wi-Fi outage and jamming starve the analysis | Broker caps (packet size, connections, inflight, queue); backend per-device cap; a gap shows as POOR_RECORDING, never as a result | `deploy/mosquitto/mosquitto.conf`; `tests/test_device_auth_broker_config.py::test_max_packet_size_leaves_margin_over_the_worst_case_frame_v2_batch`; `tests/test_frames_pipeline.py::test_gap_strip_comes_out_as_poor_recording_with_the_timing_reason` | PARTIAL (OG-06) |
| TB1-E | E | A stolen MQTT password or captured device is used to reach other topics or to keep publishing after loss | ACL limits a device to its own write topic; revocation disables the key even with a valid MAC and removes the broker user | `scripts/provision_device.py`; `tests/test_device_auth_check.py::test_valid_mac_for_a_revoked_device_is_still_refused_and_revocation_hot_reloads`; `tests/test_device_auth_broker_config.py::test_acl_devices_write_only_their_own_topic_and_the_backend_only_reads` | PARTIAL (OG-04, OG-09) |

## TB2. Broker to backend ingestion

| ID | STRIDE | Threat | Control in repo | Evidence | Status |
|---|---|---|---|---|---|
| TB2-S | S | A frame claims another device's identity or arrives on another device's topic | Topic segment must equal `dev`; unknown, disabled and wrong-key devices have distinct rejection reasons; production fails closed | `backend/device_auth.py`; `tests/test_device_auth_check.py::test_topic_must_name_the_same_device_as_the_frame`; `tests/test_device_auth_check.py::test_wrong_key_for_the_claimed_device_is_bad_mac`; `tests/test_frames_pipeline.py::test_device_auth_hook_default_fails_closed_in_production` | IMPLEMENTED |
| TB2-T | T | Malformed, out-of-range or replayed frames corrupt a strip or are analysed twice | Strict parser with a reason per rejection; replay of an earlier boot refused; sequence and timing checks turn gaps into POOR_RECORDING | `backend/frames.py`; `tests/test_frames_parser.py::test_malformed_frames_are_rejected_with_a_reason`; `tests/test_device_auth_check.py::test_replay_of_an_earlier_boot_is_rejected_after_the_device_rebooted`; `tests/test_robust_fuzz.py` | PARTIAL (OG-09) |
| TB2-R | R | Rejected or accepted frames cannot later be accounted for | Closed-set reject-reason counters; rejection logs are throttled and carry no keys or MACs | `tests/test_device_auth_check.py::test_rejection_logs_are_throttled_and_never_contain_secrets`; `tests/test_observability_metrics.py::test_reject_reason_labels_stay_in_a_closed_set` | PARTIAL (OG-10) |
| TB2-I | I | ECG, identifiers or keys leak into logs, metrics or the audit chain | Metrics carry no identifiers; a full session leaves no label or age in audit, ledger, logs or outputs; key fingerprints are not keys | `tests/test_observability_metrics.py::test_metrics_output_contains_no_identifiers`; `tests/test_privacy_api.py::test_full_session_leaves_no_label_or_age_in_audit_ledger_logs_or_outputs`; `tests/test_device_auth_store.py::test_fingerprint_is_stable_short_and_not_the_key` | IMPLEMENTED |
| TB2-D | D | An unauthenticated flood burns a real device's budget or grows tables without bound | Rate cap applied only after the MAC verifies; bucket and boot-history tables are bounded | `tests/test_device_auth_check.py::test_unauthenticated_flood_cannot_consume_a_real_devices_budget`; `tests/test_device_auth_check.py::test_dev_unauthenticated_bucket_table_is_bounded`; `tests/test_device_auth_check.py::test_boot_history_is_bounded` | PARTIAL (OG-03, OG-06) |
| TB2-E | E | Hostile payload or a loose key file turns into code execution or key disclosure | Parser never raises on hostile input; production refuses a group/world-accessible key file and keeps the last good keys on a bad edit | `tests/test_device_auth_check.py::test_never_raises_on_hostile_input`; `tests/test_device_auth_store.py::test_production_refuses_world_readable_or_group_writable_file`; `tests/test_device_auth_store.py::test_bad_edit_keeps_last_good_keys_and_reports_error` | IMPLEMENTED |

## TB3. Browser and clients to the API

| ID | STRIDE | Threat | Control in repo | Evidence | Status |
|---|---|---|---|---|---|
| TB3-S | S | Password guessing, user enumeration, forged or stolen bearer token | scrypt hashes; same 401 for unknown user and wrong password; per-(user, IP) failure throttle; HMAC-signed tokens with expiry and revocation | `backend/auth.py`; `tests/test_auth_api.py::test_unknown_user_and_bad_password_are_indistinguishable`; `tests/test_auth_api.py::test_login_throttle_per_username_and_ip`; `tests/test_auth_core.py::test_tampered_or_malformed_tokens_are_refused`; `tests/test_auth_core.py::test_token_signed_with_another_secret_is_refused` | PARTIAL (OG-02, OG-03) |
| TB3-T | T | Oversized or crafted requests, unlisted routes, parameter abuse | Every route has a role level and unknown routes need admin; body cap on declared and chunked bodies; sample and rate bounds on predict | `backend/http_limits.py`; `tests/test_auth_api.py::test_every_route_in_the_app_has_an_expected_level`; `tests/test_auth_api.py::test_unknown_routes_fail_closed_to_admin`; `tests/test_auth_api.py::test_body_cap_applies_to_chunked_uploads_without_content_length`; `tests/test_auth_api.py::test_predict_sample_cap_and_fs_bounds` | IMPLEMENTED |
| TB3-R | R | A user or caller denies an action, or failed access is not recorded | Login success and failure, forbidden and logout are written to the hash-chained audit log without passwords or tokens | `tests/test_auth_api.py::test_forbidden_is_audited_with_role_and_route_but_no_token`; `tests/test_auth_api.py::test_login_audit_never_holds_passwords_tokens_or_unknown_names` | PARTIAL (OG-08, OG-11) |
| TB3-I | I | Credentials in URLs, verbose errors, public docs or metrics, token theft from storage | Credentials in URLs are ignored; security headers; docs off in production; `/metrics` has its own gate; token kept in memory only in the dashboard | `tests/test_auth_api.py::test_credentials_in_the_url_are_ignored`; `tests/test_auth_api.py::test_security_headers_on_api_responses`; `tests/test_auth_core.py::test_docs_are_off_in_production_only`; `tests/test_observability_metrics.py::test_metrics_open_to_direct_loopback_only_by_default`; `frontend/src/api/client.test.ts::keeps the token in memory only` | PARTIAL (OG-01, OG-12) |
| TB3-I2 | I | Browser traffic is read or downgraded on the way to the proxy | Caddy automatic HTTPS (or internal CA on the LAN profile); HSTS only when behind TLS; nginx security headers at server level | `deploy/caddy/Caddyfile`; `tests/test_deploy_static.py::test_caddy_public_uses_automatic_https_and_lan_uses_internal_ca`; `tests/test_deploy_nginx.py::test_hsts_is_only_sent_behind_tls` | PARTIAL (OG-17) |
| TB3-D | D | Request floods, login storms, WebSocket storms | Per-principal predict bucket, login IP bucket, 5 s WebSocket auth timeout, nginx connection and rate limits for `/api` and `/ws` | `backend/ratelimit.py`; `tests/test_auth_api.py::test_predict_token_bucket_per_principal`; `tests/test_auth_api.py::test_ws_no_first_message_times_out_with_4401`; `tests/test_deploy_nginx.py::test_websocket_location_upgrades_and_limits_connections` | PARTIAL (OG-03, OG-17) |
| TB3-E | E | A viewer reaches operator or admin routes; machine key reaches admin; a removed user keeps access | Role matrix tested route by route; machine key capped at operator; users file re-read on change; production refuses unsafe settings | `tests/test_auth_api.py::test_role_matrix`; `tests/test_auth_api.py::test_x_api_key_cannot_reach_admin_routes`; `tests/test_auth_api.py::test_removed_user_loses_access_immediately`; `tests/test_auth_core.py::test_production_refuses_unsafe_settings` | PARTIAL (OG-14) |

## TB4. Backend to Firebase (optional path)

| ID | STRIDE | Threat | Control in repo | Evidence | Status |
|---|---|---|---|---|---|
| TB4-S | S | The backend is pointed at the wrong project, or the Firebase endpoint is impersonated | Firebase is off unless both `FIREBASE_KEY_PATH` and `FIREBASE_DB_URL` are set; the SDK uses TLS. Project identity and IAM are outside the repository | none beyond the configuration gate | OPEN GAP (OG-13) |
| TB4-T | T | Someone with write access to the database path `sensors/esp32/bpm` injects values the backend then acts on | The alert callback is `None`, so values are logged only and never reach the dashboard | `backend/firebase_service.py`; `tests/test_api_and_transport.py::test_no_remote_inference_or_cloud_alert_path` | PARTIAL (OG-13) |
| TB4-R | R | A cloud publication happens without a consent record, or cannot be linked to a consent | Publication needs a cloud-summary consent plus an acknowledgement; withdrawal stops publication | `backend/privacy.py`; `tests/test_privacy_service.py::test_cloud_gate_needs_acknowledgement_and_a_cloud_summary_consent`; `tests/test_privacy_service.py::test_withdrawn_consent_stops_publication` | PARTIAL (OG-13) |
| TB4-I | I | Identifiers or raw ECG are sent to the cloud | Summaries carry no raw ECG; pseudonymous labels only; no remote inference path | `tests/test_privacy_api.py::test_firebase_summary_needs_consent_and_acknowledgement`; `tests/test_privacy_api.py::test_full_session_leaves_no_label_or_age_in_audit_ledger_logs_or_outputs`; `tests/test_api_and_transport.py::test_no_remote_inference_or_cloud_alert_path` | PARTIAL (OG-13) |
| TB4-D | D | Firebase is unreachable or slow and blocks analysis | No test shows analysis continuing during a Firebase outage; `start()` returns early when the SDK or key is missing (code reading only) | none | OPEN GAP (OG-13) |
| TB4-E | E | The service-account key carries more rights than the backend needs | Key IAM roles live in the Google project, not in this repository | none | OPEN GAP (OG-13) |

## TB5. Backend to host storage and operator tooling

| ID | STRIDE | Threat | Control in repo | Evidence | Status |
|---|---|---|---|---|---|
| TB5-S | S | Someone replaces the users file or device key file to add themselves | Files written 0600 by atomic rename; production refuses a loosely permissioned key file; bad entries are skipped and never granted | `scripts/pulseai_users.py`; `tests/test_auth_core.py::test_user_store_skips_bad_entries_and_never_grants_them`; `tests/test_device_auth_store.py::test_production_refuses_world_readable_or_group_writable_file` | PARTIAL (OG-15) |
| TB5-T | T | The audit chain is edited, truncated, re-chained or rolled back | Hash chain plus separate HMAC receipts; startup verification; production refuses to start on a broken chain | `backend/audit_log.py`; `tests/test_audit_receipts.py::test_tail_truncation_is_caught_by_receipts_not_by_the_chain`; `tests/test_audit_receipts.py::test_rewrite_with_recomputed_hashes_is_caught_by_receipts`; `tests/test_audit_startup.py::test_production_refuses_to_start_on_a_broken_chain`; `tests/test_audit_receipts.py::test_consistent_rollback_of_chain_and_receipts_is_not_detected` | PARTIAL (OG-08) |
| TB5-R | R | Deleting receipts or running unanchored hides actions | Deleted receipts are detected through the chain; production without receipts says so; `PULSEAI_AUDIT_REQUIRE_RECEIPTS=1` is fixed in compose | `docs/ops/audit-log.md`; `tests/test_audit_receipts.py::test_deleted_receipt_tail_and_file_detected_through_the_chain`; `tests/test_audit_startup.py::test_production_without_receipts_starts_but_says_it_is_not_anchored` | PARTIAL (OG-08) |
| TB5-I | I | Secrets or key material in compose, images, bundle, logs or mounts | No secret literals in compose, no private key mounted into the backend, frontend bundle carries no key, dotfiles and env files stay out of images | `docker-compose.prod.yml`; `tests/test_deploy_static.py::test_no_secret_literals_in_compose`; `tests/test_deploy_static.py::test_backend_mounts_no_private_key_material`; `tests/test_deploy_static.py::test_frontend_secrets_are_not_baked_into_the_bundle`; `tests/test_deploy_static.py::test_dockerignore_keeps_env_files_and_git_out` | PARTIAL (OG-16) |
| TB5-D | D | Disk full or an unwritable log or ledger stops safe operation | Audit append failures are counted and re-raised; consent ledger write failure fails closed; receipt sink failure never blocks the log | `tests/test_observability_metrics.py::test_audit_append_failure_is_counted_and_reraised`; `tests/test_privacy_service.py::test_ledger_write_failure_fails_closed`; `tests/test_audit_startup.py::test_unwritable_receipt_sink_is_counted_and_never_blocks_the_log` | PARTIAL (OG-03) |
| TB5-E | E | A compromised container gains host or network reach | Read-only root, dropped capabilities, no-new-privileges, non-root user, isolated networks, only frontend and broker publish ports and only on loopback by default | `docker-compose.prod.yml`; `tests/test_deploy_static.py::test_every_service_has_the_hardening_keys`; `tests/test_deploy_static.py::test_dockerfile_runs_as_a_non_root_user`; `tests/test_deploy_static.py::test_networks_isolate_the_backend_and_broker`; `tests/test_deploy_static.py::test_only_frontend_and_broker_publish_ports_and_on_loopback` | PARTIAL (OG-06, OG-15) |

## TB6. Build and release path

| ID | STRIDE | Threat | Control in repo | Evidence | Status |
|---|---|---|---|---|---|
| TB6-S | S | A look-alike or substituted package is installed | Exact pins and sha256 hashes for every locked package, pinned installs with `--require-hashes` | `backend/requirements.lock`; `tests/test_supply_chain_lock.py::test_every_locked_package_has_sha256_hashes`; `tests/test_supply_chain_requirements.py::test_every_requirement_is_an_exact_pin` | PARTIAL (OG-07) |
| TB6-T | T | Algorithm code or `rhythm_params.json` differs from the released manifest | Release manifest hashed over algorithm, parameters and evidence; backend refuses to start in production on a mismatch | `release/manifest.json`; `tests/test_release_manifest.py::test_one_extra_byte_in_any_covered_file_fails_check`; `tests/test_release_runtime.py::test_production_refuses_a_tampered_release_by_default`; `tests/test_release_runtime.py::test_changed_parameter_file_is_a_mismatch` | PARTIAL (OG-05) |
| TB6-R | R | Nobody can show who approved or built a release | Change-control procedure; optional Ed25519 signature over the manifest, verified without OpenSSL; no signing key exists yet | `docs/regulatory/change-control.md`; `tests/test_release_signature.py::test_keygen_sign_verify_roundtrip_and_cross_check`; `tests/test_release_runtime.py::test_signed_manifest_reports_valid` | PARTIAL (OG-05) |
| TB6-I | I | Secrets or private keys are committed or copied into images | No private key committed; deploy files carry no secret material; env files kept out of the build context | `tests/test_release_signature.py::test_no_private_key_is_committed`; `tests/test_deploy_static.py::test_deploy_files_contain_no_secret_material` | PARTIAL (OG-16) |
| TB6-D | D | A yanked or removed package, or a moving base-image tag, breaks a rebuild or a rollback | Base images and tags pinned, never `latest`; rollback by previous release rather than rebuild | `deploy/scripts/rollback.md`; `tests/test_deploy_static.py::test_dockerfile_bases_are_pinned_and_not_latest`; `tests/test_deploy_static.py::test_images_are_tagged_and_never_latest` | PARTIAL (OG-07, OG-18) |
| TB6-E | E | A vulnerable or malicious dependency runs with the backend's rights | Backend runs as non-root with a read-only root; the numeric stack is frozen and excluded from automatic bumps; each package is in the SOUP register | `docs/regulatory/soup-register.md`; `tests/test_supply_chain_lock.py::test_frozen_numeric_stack_in_locks`; `tests/test_supply_chain_tooling.py::test_dependabot_does_not_propose_frozen_numeric_bumps`; `tests/test_supply_chain_register.py::test_every_locked_package_is_in_the_register` | PARTIAL (OG-07, OG-15) |

## Findings from this review that are not yet fixed

1. `backend/firebase_service.py` still subscribes to `sensors/esp32/bpm` and builds alert-style text ("Tachycardia/Stress
   detected! Triggering alert protocol") that is only logged because `on_alert=None`. `State.on_firebase_alert` in
   `backend/main.py` is unreferenced dead code. This conflicts in spirit with "no alarms" and is a TB4-T surface.
   Recommendation for the owner of that code: remove the listener and the callback, and keep
   `test_no_remote_inference_or_cloud_alert_path`. Nothing was changed here.
2. `CORS_ALLOW_ORIGINS` defaults to `*` in development (production start refuses it). Acceptable only while
   development mode stays on a loopback address; see OG-14.
