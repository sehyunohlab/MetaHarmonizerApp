# MetaHarmonizerApp — Application Note Empirical Evaluation

- Generated (UTC): `2026-12-05T18:36:00.247279+00:00`
- Engine ref: `def791593fca` (`metaharmonizer-0.4.1-py3-none-any.whl`, SHA-256 `6c543788d892953a...`)
- No-egress mode: `True`
- Target schema (CPTAC): `omicsmlprepo_cbio`

## 1. Dictionary-Scoped Corpus-Unit Deduplication

- Schemas audited: `omicsmlprepo_cbio, cbioportal, gdc, cmd`
- Declared `(schema, field, ontology_layer)` mappings: **75**
- Unique indexed `Unit` objects: **44** (3 official engine corpora + 41 custom field units)
- Deduplication ratio: **1.705x** (**41.33%** fewer indexed corpora)

| Shared Unit | Ontology | Consumers | Fields |
|---|---|---:|---|
| `ncit_terms_d63dd78ad8` | `ncit` | 6 | cmd.antibiotics_current_use, cmd.disease_response_orr, cmd.disease_response_pfs, cmd.obgyn_birth_control, cmd.obgyn_lactating, cmd.westernized |
| `mondo_0000001_descendant` | `mondo` | 5 | omicsmlprepo_cbio.disease_type, omicsmlprepo_cbio.target_condition, cmd.disease, cmd.disease_details, cmd.target_condition |
| `ncit_c100104_descendant` | `ncit` | 5 | omicsmlprepo_cbio.disease_type, omicsmlprepo_cbio.target_condition, cmd.disease, cmd.disease_details, cmd.target_condition |
| `ncit_c2991_descendant` | `ncit` | 5 | omicsmlprepo_cbio.disease_type, omicsmlprepo_cbio.target_condition, cmd.disease, cmd.disease_details, cmd.target_condition |
| `ncit_c36278_descendant` | `ncit` | 5 | omicsmlprepo_cbio.disease_type, omicsmlprepo_cbio.target_condition, cmd.disease, cmd.disease_details, cmd.target_condition |
| `ncit_c12219_descendant_ex_7962ac9d` | `ncit` | 2 | omicsmlprepo_cbio.body_site, omicsmlprepo_cbio.specimen_type |
| `ncit_c1909_descendant` | `ncit` | 2 | omicsmlprepo_cbio.treatment_name, omicsmlprepo_cbio.treatment_type |
| `ncit_c25218_descendant` | `ncit` | 2 | omicsmlprepo_cbio.treatment_name, omicsmlprepo_cbio.treatment_type |

## 2. Rank-Stable Grouped Triage Quantification

- Tables evaluated: **11** (710 total columns)
- Pending columns: **623** across **230** target groups
- Multi-column batchable groups: **117** (covering **510** pending columns)
- Overall batch compression ratio: **2.709x** (**63.08%** batch click reduction)
- Rank-scatter events avoided vs naive confidence re-sorting: **93** / 117 multi-member groups (total rank displacement avoided: **546** positions; rank-stable scatter events: **0**)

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
| `new_meta.csv` | 141 | 99 | 39 | 21 | 2.538x | 16 |

## 3. Cross-Study Decision-Reuse Ablation (Study 1 -> N)

- Studies: **10** (oracle: `frozen_corpus_consensus_oracle`)
- Conflicts, Micro F1 and Error Rate: not measured. Without external ground truth the oracle is the engine's own highest-confidence target per column, so scoring against it would only measure self-agreement. Real accuracy requires re-running with external ground truth (`--ground-truth`).

| Regime | Total Cols | Pending (Raw) | KB Reused (Schema) | Manual Needed | Pending Reduction | Studies 6-10 Reduction | KB Reused (Onto) | Conflicts | Micro F1 | Error Rate |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `off` | 569 | 524 | 0 | 524 | 0.0% | 0.0% | 0/5185 | n/a | n/a | n/a |
| `personal` | 569 | 524 | 67 | 457 | 12.79% | 17.87% | 344/5185 | n/a | n/a | n/a |
| `personal_two_curators` | 569 | 524 | 38 | 486 | 7.25% | 3.86% | 264/5185 | n/a | n/a | n/a |
| `shared` | 569 | 524 | 67 | 457 | 12.79% | 17.87% | 344/5185 | n/a | n/a | n/a |

- Cross-schema collision audit (`omicsmlprepo_cbio` vs `cmd`): **2** overlapping normalized keys would collide without `target_schema` scoping → **0** collisions with scoped KB.

## 4. Worked Public End-to-End Trace (Figure 1 Reference)

- Input: `cptac_clinical_demo.csv` (18 rows × 12 columns, target `omicsmlprepo_cbio`)
- Schema proposals: 12 columns; ontology mappings: 51 unique value rows
- Provenance breakdown: `{"personal_rule": 1, "engine_auto": 20, "human": 6, "pending": 36}`
- SSSOM 1.0 TSV: **27** mapping rows (`{"semapv:ManualMappingCuration": 7, "semapv:LexicalMatching": 20}`)
- cBioPortal clinical TSV exported columns: **12**; LinkML vocabulary gate: **2 violations before review → 0 after review** (ok=`True`)

