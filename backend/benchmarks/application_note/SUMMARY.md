# MetaHarmonizerApp — Application Note Empirical Evaluation

- Generated (UTC): `2026-12-04T15:07:40.772589+00:00`
- Engine ref: `def791593fca` (`metaharmonizer-0.4.1-py3-none-any.whl`, SHA-256 `6c543788d892953a...`)
- No-egress mode: `True`
- Target schema (CPTAC): `omicsmlprepo_cbio`

## 1. Dictionary-Scoped Corpus-Unit Deduplication

- Schemas audited: `omicsmlprepo_cbio, cbioportal, gdc, cmd`
- Declared `(schema, field, ontology_layer)` mappings: **36**
- Unique indexed `Unit` objects: **23** (1 official engine corpora + 22 custom field units)
- Deduplication ratio: **1.565x** (**36.11%** fewer indexed corpora)

| Shared Unit | Ontology | Consumers | Fields |
|---|---|---:|---|
| `ncit_c7057_descendant` | `ncit` | 5 | omicsmlprepo_cbio.disease_type, omicsmlprepo_cbio.target_condition, cmd.disease, cmd.disease_details, cmd.target_condition |
| `mondo_0000001_descendant` | `mondo` | 3 | cmd.disease, cmd.disease_details, cmd.target_condition |
| `ncit_terms_91991272bc` | `ncit` | 3 | cmd.disease, cmd.disease_details, cmd.target_condition |
| `efo_0000408_descendant` | `efo` | 2 | omicsmlprepo_cbio.disease_type, omicsmlprepo_cbio.target_condition |
| `ncit_c25464_descendant` | `ncit` | 2 | omicsmlprepo_cbio.country, cmd.country |
| `ncit_terms_291cbd553d` | `ncit` | 2 | cmd.age_unit, cmd.disease_response_os_unit |
| `ncit_terms_ddc829098e` | `ncit` | 2 | omicsmlprepo_cbio.age_group, cmd.age_group |
| `snomed_terms_bccae1fc3e` | `snomed` | 2 | omicsmlprepo_cbio.smoker, cmd.smoker |

## 2. Rank-Stable Grouped Triage Quantification

- Tables evaluated: **11** (593 total columns)
- Pending columns: **531** across **197** target groups
- Multi-column batchable groups: **97** (covering **431** pending columns)
- Overall batch compression ratio: **2.695x** (**62.9%** batch click reduction)
- Rank-scatter events avoided vs naive confidence re-sorting: **77** / 97 multi-member groups (total rank displacement avoided: **415** positions; rank-stable scatter events: **0**)

| Table | Cols | Pending | Groups | Batchable | Compression | Scatter Avoided |
|---|---:|---:|---:|---:|---:|---:|
| `Cao.csv` | 39 | 36 | 19 | 9 | 1.895x | 6 |
| `Clark.csv` | 16 | 14 | 8 | 3 | 1.75x | 2 |
| `Dou.csv` | 179 | 173 | 34 | 24 | 5.088x | 22 |
| `Gillette.csv` | 67 | 61 | 24 | 12 | 2.542x | 8 |
| `Huang.csv` | 37 | 33 | 16 | 8 | 2.062x | 8 |
| `Krug.csv` | 54 | 50 | 19 | 11 | 2.632x | 9 |
| `McDermott.csv` | 22 | 17 | 11 | 4 | 1.545x | 3 |
| `Satpathy.csv` | 82 | 75 | 22 | 11 | 3.409x | 7 |
| `Vasaikar.csv` | 45 | 42 | 24 | 8 | 1.75x | 7 |
| `Wang.csv` | 28 | 23 | 14 | 6 | 1.643x | 5 |
| `AsnicarF_2017.csv` | 24 | 7 | 6 | 1 | 1.167x | 0 |

## 3. Cross-Study Decision-Reuse Ablation (Study 1 -> N)

- Studies: **10** (oracle: `frozen_corpus_consensus_oracle`)

| Regime | Total Cols | Pending (Raw) | KB Reused (Schema) | Manual Needed | Pending Reduction | Studies 6-10 Reduction | KB Reused (Onto) | Conflicts | Micro F1 | Error Rate |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `off` | 569 | 524 | 0 | 524 | 0.0% | 0.0% | 0/5185 | 0 | 1.0000 | 0.0000 |
| `personal` | 569 | 524 | 67 | 457 | 12.79% | 17.87% | 344/5185 | 0 | 1.0000 | 0.0000 |
| `personal_two_curators` | 569 | 524 | 38 | 486 | 7.25% | 3.86% | 264/5185 | 0 | 1.0000 | 0.0000 |
| `shared` | 569 | 524 | 67 | 457 | 12.79% | 17.87% | 344/5185 | 0 | 1.0000 | 0.0000 |

- Cross-schema collision audit (`omicsmlprepo_cbio` vs `cmd`): **1** overlapping normalized keys would collide without `target_schema` scoping → **0** collisions with scoped KB.

## 4. Worked Public End-to-End Trace (Figure 1 Reference)

- Input: `cptac_clinical_demo.csv` (18 rows × 12 columns, target `omicsmlprepo_cbio`)
- Schema proposals: 12 columns; ontology mappings: 51 unique value rows
- Provenance breakdown: `{"personal_rule": 1, "engine_auto": 20, "human": 6, "pending": 36}`
- SSSOM 1.0 TSV: **27** mapping rows (`{"semapv:ManualMappingCuration": 7, "semapv:LexicalMatching": 20}`)
- cBioPortal clinical TSV exported columns: **12**; LinkML vocabulary gate: **2 violations before review → 0 after review** (ok=`True`)

