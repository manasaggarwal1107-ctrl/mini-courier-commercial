# Legal and Commercial Items Requiring Professional Review

**Nothing in this repository constitutes legal advice, and no compliance or certification is claimed** (no GDPR/DPDP/SOC 2/ISO 27001/PCI DSS attestation exists). Each item below is **REQUIRES LEGAL REVIEW** and/or **REQUIRES OWNER DECISION** before commercial launch.

| Area | What exists technically | What needs review / decision |
|---|---|---|
| Terms of service | none | Draft and approve; acceptance capture at sign-up (not implemented) |
| Privacy policy | data inventory in `THREAT_MODEL.md` (contacts, addresses, coordinates, photos, IPs) | Lawful bases, purposes, processors list, international transfers, target jurisdictions (e.g. India DPDP Act 2023, GDPR for EU customers) |
| Data processing agreement | tenant isolation, audit trails, export, closure requests | Customer-facing DPA, sub-processor list (hosting, DB, email, storage), breach-notice timelines |
| Cookie policy | essential cookies only: `mc_access`, `mc_refresh`, `mc_csrf`; `localStorage` for the courier offline queue and location preference; no analytics/ads cookies | Confirm "strictly necessary" classification per jurisdiction; banner need |
| Retention | none enforced: sessions, audit, AI audit, events, proofs, coordinates, usage, backups are kept indefinitely | Retention schedule per category; then implement deletion jobs |
| Data export & account closure | JSON export endpoint; closure requests recorded, not executed | Formal process, timelines, identity verification, what is retained (invoices for tax) |
| Tax treatment | configurable tax rates (basis points), invoice numbering, credit notes | Tax advisor per jurisdiction (GST/VAT), invoice legal fields, e-invoicing mandates |
| Payment terms | manual payment recording; sandbox subscription events | Provider selection, PCI scope (use hosted checkout), refunds/chargebacks policy, dunning |
| Plan prices | concepts with NULL prices (`price_status=draft`) | Pricing decision, currency, annual discounts, taxes in prices |
| Service levels | health checks, backups drill, runbook | SLA/SLO commitments, credits, support hours (plan support levels are placeholders) |
| Security incident handling | runbook outline | Notification duties and templates, regulator contacts |
| AI features | rule-based, audited, human-approved | Disclosure wording; if a live model provider is added: DPA, data residency, opt-out |
| Courier location & photos | opt-in, per-action only | Employee/contractor notice and consent model; retention |
| Branding / provenance | academic project history (DAA capstone) in git; academic remote configured | Owner decision before publishing the repository (carried over from Phase 01) |
