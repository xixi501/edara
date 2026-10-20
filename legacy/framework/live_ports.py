"""Live adapters never own budget, operation identity, or scientific submission.

Root owns AsyncCalls/ResourceLedger and v6 config/raw-response storage. Runtime
model selection is injected through providers/model_factory.py, preserving fake
behavior by default. Live calls use frozen LiveRunConfig, not ambient config.

providers/live.py prepare_call(profile: ModelProfile, messages, tools,
                              *, output_limit=None, parameters=None, capacity_budget=None)
-> PreparedModelCall: full wire bytes, bound upper quote and identity. Token
estimates identify their method; no byte estimate is called an exact tokenizer.
send_raw(prepared, profile) -> RawModelResponse (async): explicit credential_env
resolved only at sending, no retry/proxy/redirect, auth never persisted.
parse_response(raw) -> AIMessage: only after root durably captures raw bytes.
meter_response(raw, profile) -> Metering, independent of output format validity.
Provider failure before confirmed send may raise FrameworkError('not_sent');
otherwise root preserves unknown. Receipt/claim/settlement are never adapter jobs.

providers/model_factory.py backend_for(repo, task, *, purpose=None) returns the
appropriate deterministic fake or LiveModelDescriptor. Descriptor is BaseChatModel
compatible with _llm_type identifying profile/model but cannot send outside the
recorded boundary. Existing fake send callbacks remain for simulation only.
Root AsyncCalls.invoke detects live config. Maximum mode uses
ResourceLedger.maximum_call to plan complete input and claim atomically, with
capacity_budget read from existing campaign/task/ancestor scopes. Fixed legacy
mode retains explicit output_limit; maximum mode rejects that override. Every
role, summary and format correction shares this boundary. Saved maximum calls
are verified against their original budget snapshot, never replanned on replay.
verify_prepared_call binds complete wire, logical projection and capacity facts;
request_timeout is shared by HTTP and outer wait. No new execution controller.

providers/live_literature.py LiveLiteratureTransport(policy: RetrievalPolicy)
implements the existing search(provider, query) and fetch(source_id, url)
transport envelope. It must return original wire/body bytes even on invalid JSON
so AsyncCalls.raw persists before normalization. Never raise parsing errors before
capture. arXiv search and Crossref metadata only; fulltext PDF/source binding,
SSRF-safe explicit hosts, redirect history and forbidden-source filtering.
Raw protocol envelope uses payload plus raw_http and cost_microusd=0; models
receive only normalized authorized candidates, not unfiltered raw search payloads.

Root live profile builder grants query reformulation tied to target/gap, uniform
max_searches/max_sources and source authorization. Root builds role/account scope,
new 24/6/30 campaign and exact-case public input; old outcomes are not imported.
Runtime integration callers may pass optional output_limit/parameters to invoke;
they must not implement another ledger, sender retry loop or material shortcut.
"""
