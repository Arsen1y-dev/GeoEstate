# Shadow QA for classifying advertisement scope

This is code for the bounded VPS-only pilot. It does not call an LLM, open a
network socket, start a service, modify a parser/database, or export listing
text. Run all real data preparation, inference, and review in a private scratch
directory on the VPS; the Mac is only the SSH client. Synthetic contract
tests may run elsewhere.

## Freeze the sample and comparisons

Use the existing static 17–26 November `details.jsonl` snapshot, **not**
monitoring streams, archives with new data, or model-validation holdouts.
Begin with Saratov only. Do not copy the archive. Keep the output directory
0700 and all individual QA files 0600. The dates are predeclared UTC:
dev 17–20 November inclusive, blinded test 25–26 November inclusive.
Deduplicate by source+ID and group probable cross-posts by city/building
string, rounded area, rooms and floor. Groups observed in both folds are
excluded. Grouping by normalized address is a conservative proxy; buildings
with differing address text may still crosspost. No exact underlying unit ID.

Start with at most 40 rows per fold; use at most 12 dev rows for a preliminary
performance smoke. The selected families are intentionally stratified:
weak rules room/share, unflagged cues for room/share, routine flats, and
non-admitted/empty text. Non-populated strata remain empty. Do **not** quote
accuracy as representative of production or all cities. Split, stratum
selection and identity grouping are fixed by the code; per-run opaque sample
IDs use a separate random secret and do not encode marketplace IDs.

```sh
umask 077
python3 tooling/listing_llm_quality.py prepare \
  --archive saratov=/opt/geoestate/data/raw/saratov/details.jsonl \
  --out /tmp/geo-llm-shadow-unique/pilot --cap 40
```

Create its private parent beforehand. Freeze input, script, baseline and
blank annotation sheet SHA-256 using `sha256sum` before model or annotation.
The LLM gets only the appropriate `*-input.jsonl` with `sample_id` and capped
text. Store runner output in another 0600 file as `sample_id,label` only,
along with a separate aggregate invalid-output count. No upload or API sending.
Semantic allowlist + masking intentionally removes all unlisted words and
numbers, including addresses, IDs, contacts, URLs and arbitrary free text.
It may also remove important classification evidence. A fraction is converted
to the generic `доля_числом` cue, not the original number. Reviewers should
abstain when the remaining evidence cannot distinguish the offered object.

## Independent manual labels

Two reviewers on the VPS see only anonymous redacted text plus a blank copy
of `test-blind-labels.jsonl` each. Neither sees existing extractor flags,
baseline outputs, model labels or the stratum. Output only an enum label and
a compatible reason code; no copied quotations. Do not infer sale scope from
the portal's category, market price, property attributes mentioned in passing,
or absence of a «share» flag.

- `whole_flat` / `explicit_whole`: the listing is explicitly offering the
  apartment or studio as a complete unit. «Две комнаты в квартире» as a
  property description does not mean they are sold separately.
- `room` / `explicit_room`: explicitly sells a room (or a group of rooms
  rather than the whole unit). «Одна из комнат» may support this only where the
  object of sale is clear.
- `share` / `explicit_share`: offers a fractional ownership share, even
  if the share confers practical use of a room. No positive class merely from
  «несколько собственников» or «долевая собственность».
- `unknown` / `contradiction`, `insufficient` or `other_asset`: redactions,
  conflicting offers, ambiguous title/body, leases or non-flat assets without
  clear evidence of one of the covered sale classes.
- JSON null = not annotated, **not** a model/gold abstention. Preserve nulls
  and count separately. Independent disagreements may be resolved by a third
  blinded reviewer; otherwise count and exclude from matched metrics.

The withheld comparator is an explicit frozen deterministic reference
mirroring the existing extractor share/room checks, plus the same declared
whole-title acceptance policy. It is not ground truth or a claim that all
current pipeline branches implement the same four outputs. The baseline uses
the existing raw rule inputs on the VPS and therefore is not handicapped by
redaction, while the LLM only receives redacted text.

Freeze the prompt, decoding, runtime/model digests and limits on dev before
reading test labels or running test inference. Keep complete test ID coverage.
If local checks stop before the full set, report partial execution separately;
never omit unstable rows from the test metric.

```sh
python3 tooling/listing_llm_quality.py score \
  --input /tmp/.../test-input.jsonl --baseline /tmp/.../test-withheld-baseline.jsonl \
  --annot-a /tmp/.../review-a.jsonl --annot-b /tmp/.../review-b.jsonl \
  --pred /tmp/.../test-predictions.jsonl
```

Primary guard is false whole-flat admissions on independently labeled room,
share or unknown. Also report paired repaired/new false admissions, confusion,
per-class recall, whole-flat recall, abstention and annotation completeness.
No promotion on a weak-reference-only run, zero/missing positive classes, or a
small unresolved cohort. Treat the first 40 rows as feasibility only before
deciding whether a much larger separately frozen sample is warranted.
Performance is measured on the VPS by the runner, separately from grading:
model load time, median/p95 warm latency, throughput, aggregate invalids,
peak RSS/cgroup pressure, and existing parser/worker health, against a stable
bounded single-process configuration. Do not quote Mac timings.

```sh
python3 -W error::ResourceWarning -m unittest -v tests/test_listing_llm_quality.py
```
