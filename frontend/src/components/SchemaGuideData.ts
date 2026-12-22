import type { EngineTargetSchema } from '../api/client';

export interface TargetSchemaGuideEntry {
  key: string;
  shortName: string;
  badge?: string;
  domain: string;
  namingStyle: string;
  defaultFields: number;
  ontologyCoverage: string;
  hasOntologyDictDefault: boolean;
  whenToUse: string;
  difference: string;
  bestExports: string;
}

/**
 * Curator-facing decision guide grounded in the installed MetaHarmonizer
 * SchemaRegistry artifacts (shbrief/MetaHarmonizerSchemaRegistry). Live field
 * counts and ontology-dictionary metadata are merged from `/api/v1/target-schemas`.
 * A field is ontology-rooted when its data dictionary's dynamic.enum or
 * static.enum names an ontology term; the lists name ontologies used by two or
 * more such fields.
 */
export const TARGET_SCHEMA_GUIDES: TargetSchemaGuideEntry[] = [
  {
    key: 'omicsmlprepo_cbio',
    shortName: 'cBioPortal curated (lab vocabulary)',
    badge: 'Recommended default',
    domain: 'Cancer clinical metadata (OmicsMLRepo v3.4.0)',
    namingStyle: 'snake_case (e.g. cancer_type, body_site, age_at_diagnosis)',
    defaultFields: 44,
    ontologyCoverage:
      '22 of 44 fields ontology-rooted (NCIt, MONDO, HANCESTRO) with dynamic.enum.exclude filtering',
    hasOntologyDictDefault: true,
    whenToUse:
      'Best starting choice for most cancer clinical studies when you want harmonized snake_case fields plus high-precision ontology CURIEs across diagnosis, anatomy, ancestry, and treatment.',
    difference:
      'Uses OmicsMLRepo snake_case field names (not native UPPERCASE cBioPortal IDs) and ships exclusion rules that prevent false anatomy/disease matches.',
    bestExports: 'Harmonized CSV (4 curated columns/field), SSSOM TSV, Labeled corpus',
  },
  {
    key: 'cbioportal',
    shortName: 'cBioPortal clinical attributes',
    domain: 'Direct cBioPortal portal import (v0.2.0)',
    namingStyle: 'UPPERCASE portal IDs (e.g. CANCER_TYPE, OS_STATUS, DFS_MONTHS)',
    defaultFields: 52,
    ontologyCoverage:
      '3 of 52 fields ontology-rooted (DFS_STATUS, OS_STATUS, TREATMENT_TYPE — NCIt)',
    hasOntologyDictDefault: true,
    whenToUse:
      'Choose when importing directly into a cBioPortal instance that expects native UPPERCASE clinical attribute headers (AGE, OS_STATUS, DFS_MONTHS, AGENT, ASCN.*) for validateData.py.',
    difference:
      'Targets native cBioPortal UPPERCASE header IDs (863 aliases) with minimal per-field ontology roots (3/52 vs 22/44 in cBioPortal curated).',
    bestExports: 'cBioPortal TSV & Study Folder ZIP (ready for validateData.py)',
  },
  {
    key: 'gdc',
    shortName: 'GDC — cancer (CPTAC / TCGA)',
    domain: 'Comprehensive NCI GDC Data Model',
    namingStyle: 'snake_case GDC properties (736 fields, 9,219 aliases)',
    defaultFields: 736,
    ontologyCoverage:
      '356 Stage-2 allowed-value dicts for column matching; no per-field ontology CSV (uses general ontology lookup)',
    hasOntologyDictDefault: false,
    whenToUse:
      'Choose for wide, multi-module TCGA/CPTAC/GDC tables covering detailed biospecimens, pathology, exposures, treatments, and follow-up attributes beyond cBioPortal.',
    difference:
      '16× larger target vocabulary (736 fields + 356 Stage-2 value dicts) for granular header mapping, without a dedicated OmicsMLRepo per-field ontology dictionary.',
    bestExports: 'Harmonized CSV, Mapping Report JSON, SSSOM TSV',
  },
  {
    key: 'cmd',
    shortName: 'curatedMetagenomicData (cMD)',
    domain: 'Human microbiome & metagenomics cohorts (v0.4.0)',
    namingStyle: 'snake_case microbiome fields (e.g. body_site, westernized, control)',
    defaultFields: 71,
    ontologyCoverage:
      '33 of 71 fields ontology-rooted (NCIt, UBERON, MONDO, HANCESTRO, SNOMED)',
    hasOntologyDictDefault: true,
    whenToUse:
      'Choose for non-cancer human microbiome studies (gut/stool, oral, skin, vaginal cohorts with antibiotics, BMI, country, sequencing platform, and case/control disease status).',
    difference:
      'Dedicated microbiome schema with the most ontology-rooted fields (33/71, 31 Stage-2 value dicts) tuned for non-oncology cohorts.',
    bestExports: 'Harmonized CSV, SSSOM TSV, Labeled corpus',
  },
];

export function mergeSchemaGuides(liveSchemas?: EngineTargetSchema[]) {
  const byKey = new Map((liveSchemas ?? []).map((s) => [s.key, s]));
  return TARGET_SCHEMA_GUIDES.map((guide) => {
    const live = byKey.get(guide.key);
    return {
      ...guide,
      label: live?.label ?? guide.shortName,
      fields: live?.fields ?? guide.defaultFields,
      hasOntologyDict: live?.has_ontology_dict ?? guide.hasOntologyDictDefault,
      installed: liveSchemas ? byKey.has(guide.key) : true,
    };
  });
}
