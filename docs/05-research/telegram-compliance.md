# Telegram Data Collection & AI Compliance Gate

**Critical: must be addressed before non-synthetic production data ingestion.** This is an engineering risk interpretation of current platform terms, not legal advice.

## Verified terms (retrieved 2026-11-18)
- [Telegram Terms of Service for Content Licensing](https://telegram.org/tos/content-licensing) say access to user-generated content outside ordinary intended use is prohibited except limited legitimate third-party-client/bot/mini-app allowances subject to terms and privacy law.
- Same terms specifically prohibit scraping, indexing, harvesting, aggregation or use of platform-derived data for training, fine-tuning, validation, development, enhancement, benchmarking or deployment of AI/ML systems. An exception may be granted with **all relevant users' explicit, informed, affirmative and continued consent** narrowly scoped to specific content/chat/context. It must not be assumed that group-admin permission alone meets this exception.
- [Telegram API Terms](https://core.telegram.org/api/terms) incorporate content-licensing terms and require privacy safeguards and obtaining one's own API ID.
- [Telegram Bot Developer Terms](https://telegram.org/tos/bot-developers) prohibit bulk harvesting for AI products and set purpose/data constraints.

## Concrete impact on user's plan
`User-account MTProto listener → Telegram group feed → AI extractor` is **not automatically allowed**. Even if source group is public, technical access does not authorize mass aggregation or AI processing. Using the content for **inference only** must not be assumed exempt from these broad clauses; obtain qualified legal/platform guidance and permission. No architecture document grants platform license.

## Recommended data strategy
1. **Approved live groups**: connect a Telegram user session to groups on the allowlist and record participants’ consent and message scope before processing updates.
2. **Partner-admin and relevant-user consent**: for existing groups, establish exact data scope, user-by-user consent where required, revocation workflow, and preserve evidence of rights; seek explicit platform authorization/clarification if needed.
3. **Synthetic or fully licensed fixtures** for local/test extraction development (never copy unauthorized group history into fixtures).
4. **Two independent permission flags** in registry: `collection_allowed`, `ai_processing_allowed`; AI disabled unless both validated for the specific message/source/user context.
5. Non-AI deterministic extraction fallback if legally permitted collection without AI rights, but do not assume collection itself is permitted.

## Implementation contract
`SourceAuthorization{source_id, purpose, allowed_message_scopes, participants_consent_refs, collection_allowed, ai_processing_allowed, effective_from, expires_at, revoked_at, policy_revision, proof_ref}`; `authorization.check(message, purpose)` before raw persistence **and again** before LLM dispatch. Fail closed on unavailable registry; no AI queue with uncertain authorization.

## User rights and processing
- Privacy notice explains collection, ad public display, contacts visibility, retention and deletion rights.
- Protect user identifiers/contacts; don't expose raw group messages or forward author metadata publicly unless explicitly allowed.
- Source revocation: block new ingestion, fan-out suppression/deletion event, stop queued LLM jobs, purge caches and projections as appropriate.
- Data residency/cross-border transfers and personal data processing rules in Uzbekistan need jurisdiction-specific legal review; no unsupported claim of automatic legality.

## Release checklist
- [ ] Written scope and operator authorization documented for every source.
- [ ] Relevant user consent and platform permission reviewed as needed.
- [ ] AI permission proven separately for every AI path; provider use reviewed.
- [ ] Withdrawal/deletion tests pass.
- [ ] Production logger, dashboards, external tools receive no raw/PII by default.
- [ ] Legal review/Telegram clarification obtained for group ingestion + LLM processing strategy.

**If permission remains unresolved:** keep real group processing paused and validate the pipeline with synthetic data.
