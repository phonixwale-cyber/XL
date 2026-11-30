# Features checklist

Every feature mapped to the automated test(s) that prove it. All tests are in `tests/`. 326 tests pass, and
`ruff` and `mypy` report zero errors. Coverage: 97% for `app/services` + `app/payments`, 94% overall.

Legend for files: **cust** = `test_handlers_customer.py`, **dep** = `test_handlers_deposit_support.py`,
**adm** = `test_handlers_admin.py`, **ord** = `test_orders_workers.py`, **pay** = `test_payments_core.py`,
**chain** = `test_chain_clients.py`, **prov** = `test_provider_client.py`, **price** = `test_pricing_fx.py`,
**wal** = `test_wallet_catalog.py`, **infra** = `test_infra.py`, **cfg** = `test_config_utils.py`.

## Config, infrastructure, reliability
| Feature | Test(s) |
|---|---|
| Clear error naming each missing/invalid env var, secrets never echoed | cfg `test_settings_errors_name_the_variable`, `test_missing_required_message` |
| Address validation (TRON base58check, EVM, TON raw/friendly) | cfg `test_tron_addresses`, `test_evm_helpers`, `test_ton_address_normalization` |
| Secret redaction in logs, log rotation, fallback when log dir unwritable | cfg `test_redacting_filter` |
| Alembic migration == ORM schema on an empty DB | infra `test_alembic_upgrade_matches_models` |
| Global error handler: log, LOG_CHAT_ID (throttled, redacted), friendly reply, error-spike alert | infra `test_global_error_handler`, `test_error_handler_marks_blocked_and_spike_alert`, `test_handler_exception_goes_through_error_router` |
| Forbidden → user marked as having blocked the bot | infra `test_error_handler_marks_blocked_and_spike_alert`, `test_notifier_retry_after_forbidden_and_split` |
| RetryAfter handled, long text split (4096), photos/documents | infra `test_notifier_retry_after_forbidden_and_split` |
| Group messages throttled (≈20/min), owner alerts deduplicated | infra `test_rate_limiter_waits`, `test_notifier_owner_alert_dedupe_and_staff` |
| Callback queries always answered; "too old" / "not modified" ignored; edit fails → new message | infra `test_answer_cb_swallows_too_old`; cust `test_edit_failure_falls_back_to_new_message`, `test_photo_message_callback_sends_new_message` |
| Every callback_data ≤ 64 bytes | infra `test_callback_data_fits_64_bytes`, `test_every_button_sent_during_tests_fits`, `test_draft_token_length_is_bounded` |
| User text HTML-escaped in every template | infra `test_texts_escape_user_values` |
| Per-user throttling (Redis), owners exempt | infra `test_throttle_middleware` |
| Groups ignored (private chat only), bot senders / edited messages ignored | cust `test_group_messages_are_ignored`; infra `test_bot_senders_are_ignored`, `test_edited_messages_are_ignored` |
| Workers never crash the bot, stop gracefully | infra `test_worker_loop_survives_errors_and_stops` |
| Start-up self-check; failing dependency disables only its feature | infra `test_self_check_reports_and_pauses_on_bad_key`, `test_check_networks_disables_on_decimals_mismatch`, `test_run_exits_cleanly_when_dependencies_fail`, `test_fetch_me_retries_and_token_rejection` |
| Exactly one polling instance (Redis lock) | infra `test_polling_lock` |
| Workers wired (submitter, poller, sync, watchers, broadcast, heartbeat…) | infra `test_build_networks_and_workers` |
| Heartbeat for Docker healthcheck, daily report 09:00 local | adm `test_daily_report_and_heartbeat` |
| Probe script summary | infra `test_probe_summary` |

## Provider client (smmfree)
| Feature | Test(s) |
|---|---|
| POST form body with `key` in body (never URL) | prov `test_key_sent_in_form_body_not_url` |
| Error field mapping (all documented messages) | prov `test_error_mapping`, `test_add_order_success_and_error` |
| Not-sent vs maybe-sent classification (connect/timeout/proxy/read/write/protocol) | prov `test_transport_error_classification` |
| HTML / 5xx / missing id / 429 | prov `test_add_order_html_and_5xx_and_missing_id`, `test_http_429_maps_to_too_many_requests` |
| `add` never retried; safe reads retried with backoff | prov `test_add_order_is_never_retried`, `test_reads_retry_then_succeed`, `test_reads_give_up_and_raise_last`, `test_reads_do_not_retry_hard_errors` |
| Defensive parsing (strings, empty values, undocumented fields optional) | prov `test_services_parsing_from_fixture`, `test_parse_service_variants`, `test_parse_services_dict_and_duplicates`, `test_order_status_parsing`, `test_balance_bad_payloads` |
| Case-insensitive statuses incl. Canceled/Cancelled; unknown | prov `test_status_normalization` |

## Catalog & pricing
| Feature | Test(s) |
|---|---|
| Sync: create, update, price changes, provider removals auto-disabled, restore | wal `test_service_sync_lifecycle`; adm `test_manual_sync_and_cooldown`; infra `test_service_sync_worker` |
| Non-Default types imported disabled/hidden and not enable-able | wal `test_service_sync_lifecycle`; adm `test_service_admin_edits` |
| Platform/category derivation, "Other" fallback | wal `test_detect_platform`, `test_detect_category_and_derive` |
| Price formula, margin precedence (service > category > global) | price `test_resolve_margin_precedence`, `test_price_formula_and_rounding_up`, `test_pricing_service_overrides_and_loss_guard` |
| Floors (min price/1000, min charge), rounding up | price `test_floors`, `test_pricing_service_overrides_and_loss_guard` |
| Loss guard blocks order + alerts owner | price `test_pricing_service_overrides_and_loss_guard`; cust `test_order_paused_and_loss_guard` |
| FX auto with fallbacks, glitch rejection, manual mode, staleness (48 h) alert | price `test_fx_update_with_fallback`, `test_fx_rejects_glitches`, `test_fx_manual_mode_and_inr_shop`, `test_fx_staleness`; infra `test_fx_worker_alerts_when_stale` |
| Never price without a rate | price `test_pricing_requires_fx`; cust `test_order_without_fx_is_blocked` |
| TON/USD two+ sources, fallback, cache; hide TON without price | price `test_ton_price_fallback_and_cache`, `test_ton_price_all_fail`, `test_ton_sources_parsers`; dep `test_deposit_menu_hides_unavailable_networks` |
| USDT = 1 USD; INR shop conversions | price `test_rate_in_shop`, `test_build_quote_inr_shop` |

## Wallet & ledger
| Feature | Test(s) |
|---|---|
| Every change writes the ledger; balance == ledger sum; `/audit` | wal `test_credit_debit_and_ledger_integrity`, `test_audit_detects_mismatch`; adm `test_audit_command_and_ledger_check` |
| Atomic conditional debit; two simultaneous orders can't overdraw | wal `test_concurrent_debits_cannot_overdraw`; ord `test_concurrent_orders_cannot_overdraw` |
| Idempotent credits / refunds | wal `test_idempotent_credit`; ord `test_refund_idempotency_key_blocks_double_refund` |

## Customer features
| Feature | Test(s) |
|---|---|
| `/start` upsert, owner role, owner-editable welcome, `ref_<id>` (fixed at first start, no self-referral), `ticket_<id>` staff-only | cust `test_start_*`, `test_ticket_deeplink_for_non_staff_is_refused`; dep `test_staff_deeplink_opens_ticket` |
| `/menu`, `/help`, FAQ, profile, balance (incl. last deposits) | cust `test_menu`, `test_help_command_and_button`, `test_help_faq_profile_callbacks`, `test_balance_command_and_button`, `test_profile_button_lists_deposits` |
| Every menu button and command works from ANY state; `/cancel` from every FSM state | adm `test_menu_buttons_and_commands_work_from_every_state`, `test_cancel_from_every_customer_state`, `test_cancel_from_admin_states`, `test_staff_commands_work_from_customer_and_admin_states`; cust `test_menu_button_works_inside_flow`, `test_cancel_without_state` |
| Unexpected input in a flow re-prompts with a hint | cust `test_unexpected_input_in_order_flow_reprompts`, `test_unknown_text_gets_hint`, `test_unsupported_message_type_gets_hint` |
| Catalog Platform → Category → Service, 8/page, Back, stale buttons | cust `test_catalog_navigation`, `test_catalog_pagination`, `test_catalog_stale_buttons`, `test_catalog_empty` |
| Search by keyword or service ID | cust `test_search_by_keyword_and_id` |
| Order FSM: link validation, quantity bounds, confirmation card, balance after | cust `test_full_order_flow` |
| Insufficient balance → shortfall + Add Funds | cust `test_order_insufficient_balance_shows_shortfall` |
| Idempotent confirm (double tap, concurrent taps), keyboard removed on first tap | cust `test_double_tap_confirm_creates_one_order`, `test_concurrent_double_tap`, `test_full_order_flow` |
| Price recomputed at confirm; re-ask if changed | cust `test_order_price_change_reconfirm` |
| Ordering paused → "temporarily unavailable", not charged | cust `test_order_paused_and_loss_guard` |
| My Orders list/detail/`/order <id>`, ownership checks | cust `test_my_orders_list_detail_and_order_command`, `test_orders_of_others_are_hidden` |
| 🔄 Refresh (rate-limited), ♻️ Refill / ⛔ Cancel open tickets | cust `test_order_refresh_rate_limited_and_applies_status`, `test_refill_and_cancel_requests_open_tickets` |
| Referral link & bonus | cust `test_referral_callback_disabled_and_enabled`; pay `test_referral_bonus_on_deposit` |
| Banned user, maintenance mode (staff keep access) | cust `test_ban_and_maintenance`; adm `test_ban_unban_message_notes_history` |
| White-label: provider IDs only in staff views | adm `test_order_admin_refunds_and_uncertain` (provider ID in admin card); cust `test_my_orders_list_detail_and_order_command` (customer detail) |

## Order processing
| Feature | Test(s) |
|---|---|
| Submitter success → processing, first check in 2 min | ord `test_submit_success` |
| Error reply → failed + full refund + clear user message | ord `test_submit_error_reply_fails_and_refunds` |
| Incorrect service ID → disable service + sync | ord `test_incorrect_service_disables_and_requests_sync` |
| Not enough funds / Invalid API key → pause, refund, owner alert; auto-resume | ord `test_funds_or_key_error_pauses_ordering`, `test_provider_health_low_balance_and_auto_resume`, `test_provider_health_invalid_key_pauses` |
| Too many requests → back off and retry | ord `test_too_many_requests_requeues` |
| Never sent → retry ≤ 30 min then refund | ord `test_not_sent_retries_then_fails_after_30_minutes`, `test_queued_orders_expire_when_paused` |
| Maybe sent → uncertain, never retried, staff alerted; startup `submitting` → uncertain | ord `test_maybe_sent_marks_uncertain_without_retry`, `test_stuck_submitting_becomes_uncertain_on_start` |
| Poller: completed / partial (refund once, rounded down) / canceled (full refund) / unknown (3-day alert) | ord `test_poller_completed`, `test_poller_partial_refunds_exactly_once`, `test_poller_canceled_full_refund`, `test_poller_in_progress_and_unknown`, `test_poller_errors_back_off` |
| Profit = charge − refunds − provider cost (status charge or rate × qty) | ord `test_compute_cost_variants`, `test_poller_completed` |
| Manual refunds (full/partial), resolve uncertain (placed / not placed) | ord `test_admin_refunds_and_uncertain_resolution`; adm `test_order_admin_refunds_and_uncertain`, `test_force_refresh` |

## Crypto payments
| Feature | Test(s) |
|---|---|
| Unique cents offsets, widening, reservation until expiry + 15 min, concurrency-safe | pay `test_allocate_unique_amount_and_widening`, `test_invoice_unique_amounts_and_reservation`, `test_concurrent_invoice_allocation_never_collides`, `test_new_invoice_cancels_old_but_keeps_slot` |
| One pending invoice per user per network (old canceled, slot kept); expiry job | pay `test_new_invoice_cancels_old_but_keeps_slot`, `test_expire_due`; chain `test_invoice_expiry_worker_notifies` |
| Matching rules: exact, wrong amount, late/early, paid, fake token contract, unconfirmed, grace, canceled invoice | pay `test_unique_amount_matching_rules`, `test_wrong_amount_and_fake_contract_unmatched`, `test_late_usdt_transfer_unmatched`, `test_second_payment_to_paid_invoice_is_unmatched` |
| TON comment matching (trim, case-insensitive), late payment rate, address normalization | pay `test_comment_matching_rules`, `test_comment_credit_rate_after_expiry`, `test_ton_comment_match_and_late_payment_rate`; cfg `test_ton_address_normalization` |
| Crediting in one transaction; same transfer seen twice (or concurrently) credited once | pay `test_exact_match_credits_full_amount`, `test_same_transfer_twice_credited_once`, `test_same_transfer_concurrently_credited_once` |
| Unmatched queue: credit to user / ignore | pay `test_manual_credit_and_ignore`; adm `test_payments_limits_and_unmatched_credit`, `test_unmatched_ignore` |
| Tx-hash verification shown to staff, one-tap approve, never double credit | dep `test_verify_tx_and_one_tap_approve`, `test_verify_without_hash_and_not_found`; pay `test_credit_verified_never_double_credits` |
| TronGrid: confirmed-only, contract re-check, fingerprint pagination, decimals, 429/5xx/HTML/timeout | chain `test_trc20_*` |
| BSC: eth_getLogs (topic0 + topic2), confirmations, RPC failover, decimals + chain id, receipts | chain `test_bep20_*` |
| toncenter: X-API-Key, comments, skip bounced/outgoing, pagination, lookup, errors | chain `test_ton_*` |
| Watchers: cursor persistence, fast/slow cadence, backoff, 15-min alert, re-check paused network | chain `test_watcher_credits_and_persists_cursor`, `test_watcher_failure_alert_after_15_minutes`, `test_watcher_rechecks_paused_network` |
| Add Funds UI: networks, presets, custom amount, invoice + QR + warning, TON wallet link, I've paid (rate-limited), cancel, history, payment problem | dep `test_deposit_*`, `test_ton_invoice_has_comment_and_wallet_link`, `test_custom_amount_flow`, `test_paid_button_checks_chain_and_credits`, `test_cancel_invoice_and_ownership`, `test_payment_problem_opens_ticket_with_txhash` |

## Support desk
| Feature | Test(s) |
|---|---|
| New ticket: category → optional order/invoice → text/photo/document; staff notified with deep link | dep `test_support_menu_and_new_ticket_flow`, `test_ticket_categories_and_other` |
| Max 3 open tickets, rate limit | dep `test_ticket_limit_three_open`, `test_ticket_categories_and_other` |
| My Tickets: list, thread, reply, close; ownership | dep `test_my_tickets_view_reply_close` |
| Staff: queues, view (user card, linked order with provider ID / invoice), reply, internal note, assign, close, reopen | dep `test_staff_queues_view_assign_reply_note_close`, `test_staff_media_reply_and_swipe_reply` |
| Swipe-replies (staff and customers) | dep `test_staff_media_reply_and_swipe_reply`, `test_user_swipe_reply_goes_to_ticket`, `test_assigned_staff_gets_user_messages_privately` |
| Quick replies (manage + send) | dep `test_quick_replies_manage_and_send` |
| Auto-close after 72 h waiting on user | dep `test_ticket_autoclose_worker` |
| Notification toggle | dep `test_ticket_notifications_respect_toggle` |
| Non-staff / support role limits on staff callbacks | dep `test_non_staff_cannot_use_staff_callbacks` |

## Admin panel
| Feature | Test(s) |
|---|---|
| Every admin button responds for the owner, and every `AdmCb` in the code is in the test list | adm `test_every_admin_button_responds_for_owner`, `test_button_list_covers_every_admin_callback_in_code` |
| Server-side role checks: non-staff denied, support read-only, admin can't manage staff | adm `test_regular_user_is_denied_admin_callbacks`, `test_role_boundaries`, `test_staff_management_owner_only` |
| Dashboard | adm `test_admin_menu_and_dashboard` |
| Pricing: margins (global/category/service), floors, preview, FX mode/rate, reset | adm `test_pricing_inputs`, `test_fx_toggle_requires_manual_rate_and_update`, `test_service_admin_edits` |
| Services: browse, search, enable/disable, rename, description, custom min/max, platform mapping, price changes, sync | adm `test_service_admin_edits`, `test_category_admin_edits_and_search`, `test_manual_sync_and_cooldown` |
| Users: search (ID/@username/order ID), full card, add/deduct (ledger, audit, user + owner notification), ban/unban, message, notes, history views | adm `test_user_search_and_balance_edits`, `test_ban_unban_message_notes_history` |
| CSV exports (users, orders, deposits, ledger) as documents, formula-injection safe | adm `test_exports_send_csv_documents`, `test_csv_formula_injection_is_neutralized` |
| Payments panel: networks/addresses read-only, limits, recent deposits, unmatched, daily totals | adm `test_payments_limits_and_unmatched_credit` |
| Broadcast: text/photo + URL button → preview → confirm → background send, RetryAfter/blocked handling, stats, resume | adm `test_broadcast_flow_and_worker`, `test_broadcast_photo_preview_failure_and_stop`, `test_broadcast_resumes_from_cursor` |
| Settings: maintenance, texts (HTML validated), referral on/off + %, low balance, auto-close, notification toggles, resume ordering | adm `test_settings_toggles_and_values`, `test_settings_texts_validate_html` |
| Staff management (owner only) + chat-scoped commands | adm `test_staff_management_owner_only`; cust `test_set_commands_helpers` |
| Audit log of admin actions | adm `test_pricing_inputs`, `test_user_search_and_balance_edits` (audit rows asserted), `test_every_admin_button_responds_for_owner` |

## Deployment
| Item | How it was verified |
|---|---|
| `docker compose up -d --build` on an empty DB | Run manually during the build: Postgres/Redis healthy, no published ports, migrations applied automatically, bot reached `getMe` (Telegram is blocked in the build sandbox) |
| Backup / restore | `docker compose run --rm backup once` produced a dump; restoring it with the `make restore` pipeline succeeded |
| `make test` (ruff + mypy + pytest in containers) | Ran in Docker: 324 tests passed (the 2 later-added tests ran in the venv) |
