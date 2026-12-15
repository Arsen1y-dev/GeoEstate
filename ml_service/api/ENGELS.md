# Engels market API (local preview, off by default)

- Catalog: dedicated data/processed/engels/enriched_listings.csv. The runtime
  does not copy, infer from or search Saratov for an Engels import. Existing
  legacy import discovery among Moscow, St Petersburg and Saratov is unchanged.
- Admission requires city=engels, matching marketplace identifier and URL,
  and one of two independent checks: a point inside a verified official WGS84
  **city proper** boundary, or an exact structured settlement name (not a
  district, a collection filter, or free text). The latter is provided by a
  trusted ingestion stage as locality=Энгельс with locality_evidence equal
  to gar_settlement or marketplace_structured_settlement, after checking the
  source's settlement type. The current legacy files do not supply this proof.
- Without the verified polygon, an independent address-linked point is required
  for maps/nearby results. A trusted ingestion stage may attest it as
  coordinate_evidence=gar_address_point or marketplace_settlement_address_point.
  A verified settlement with no verified point can inform city-level statistics
  but has no pin, H3 cell or computed distance. Generic regional bounds are only
  a numeric plausibility check and never establish locality.
- The optional tracked district_boundaries/engels-city.geojson is an official
  WGS84 city outline (GeoJSON, city=engels, scope=city_proper, one polygonal
  feature, provenance.verification=official_wgs84_verified). A native МСК‑64
  asset, guessed transformation, city bounding box or administrative district
  layer must not be used in its place. Raw native points do not create a public
  WGS84 layer. Without an independently validated transformed artifact there is
  no outline; no formal districts are represented.
- History and Favorites require the same verified catalog key (source, offer_id)
  plus explicitly city=engels observations in the corresponding dedicated log.
  Unknown city or country, same IDs from another source, Saratov observations
  and first-seen-only dates do not substitute for confirmed observations.
  Calendar dates follow Europe/Saratov (UTC+4); Engels analytics has its own
  observation window without changing the existing three-city period.
- GEOESTATE_ENABLE_ENGELS=1 is a deliberate local preview switch, not a way to
  admit legacy data. The generic model-info lists Engels only when the switch
  is set and at least one independently admitted, active observation has an
  actual date, asking price and apartment area. Explicit model-info?city=engels
  reports market/map/district capability and forecast_supported=false,
  trained_city=null, no metrics; map capability additionally requires a
  confirmed usable point. Read-only data routes are off without the switch.
- Predict, explain, both forecast shortlists, and live rechecks are explicitly
  unavailable for Engels. No forecasts, inherited weights, fabricated market
  samples or claims about transaction prices. The production flag should stay
  off until real provenance-qualified data have been validated.

## Aggregate-only historical capture archive

A deduplicated and settlement/building-verified GAR input can mark rows
observation_scope=historical_only. Such rows use the actual timezone-aware
parsed_at capture timestamp, asking price and apartment area. Blank or dated
statuses and real or supplied coordinates do not create an availability event
or a map pin from these rows. There is no exposure through listing imports,
building hints, nearby listings, the map, Favorites tracking or listing history.

With the explicit preview switch and verified captures, model-info also reports
archival_market_supported and returns market_observation_scope=historical_only,
the count of usable capture observations and their first/last local days.
Analytics counts each verified source/offer at most once per local day and
publishes an aggregate, dated sample distribution and daily price medians.
Window stocks, lifecycle, withdrawals and repricing are not evaluated and are
returned as null. The dated sample is about captured offer prices, not current
inventory, availability, asking prices today or transactions.

Explicit `market-analytics?city=engels&observation_scope=live` keeps city observations
separate from archive. The legacy default prefers the archive when one exists.
`live_market_supported` is independent of archive availability. The read-only
`valuation-catalog/engels-observations` lists dated, verified non-share apartments
confirmed within the last 24 hours, not guaranteed availability or undervaluation.
Older confirmed observations remain in the city reports and history.
