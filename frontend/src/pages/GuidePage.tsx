import { useCallback, useEffect, useRef, useState, type ComponentType } from 'react';
import { Link } from 'react-router-dom';
import * as Dialog from '@radix-ui/react-dialog';
import { motion, useReducedMotion, useScroll, useSpring } from 'framer-motion';
import {
  ArrowDown,
  ArrowLeft,
  ArrowRight,
  BarChart3,
  BookOpen,
  ChevronDown,
  ChevronUp,
  Cpu,
  Database,
  Download,
  ExternalLink,
  FileDiff,
  Keyboard,
  Lock,
  MessageSquarePlus,
  Play,
  ShieldCheck,
  SlidersHorizontal,
  Sparkles,
  Table2,
  Upload,
  X,
  ZoomIn,
} from 'lucide-react';
import Brand from '../components/Brand';
import OntologyIcon from '../components/icons/OntologyIcon';
import ThemeToggle from '../components/ThemeToggle';
import { Card, CardBody } from '../components/ui/Card';
import { useAuth } from '../context/AuthContext';
import { useServerConfig } from '../hooks/queries';
import { useTour } from '../components/Walkthrough';
import { TARGET_SCHEMA_GUIDES } from '../components/SchemaGuideData';
import { useAutoAcceptThreshold } from '../hooks/queries';
import { withAutoAccept } from '../lib/confidence';
import { scrollLockHolds, stepForProgress, type ScrollLock } from '../lib/guideScroll';
import stepUploadImg from '../assets/guide/step-upload.webp';
import stepConfigureImg from '../assets/guide/step-configure.webp';
import stepSchemaImg from '../assets/guide/step-schema.webp';
import stepOntologyImg from '../assets/guide/step-ontology.webp';
import stepQualityImg from '../assets/guide/step-quality.webp';
import stepExportImg from '../assets/guide/step-export.webp';
import stepDownloadsImg from '../assets/guide/step-downloads.webp';

type CalloutColor = 'blue' | 'violet' | 'emerald' | 'amber';

interface CalloutAnnotation {
  num: number;
  label: string;
  detail: string;
  color: CalloutColor;
  /** Exact percentage bounding box measured on the 1280×800 screenshot. */
  box: { left: number; top: number; width: number; height: number };
  /** Place the tiny numbered badge along the outer edge so it never covers content. */
  pinPlacement?: 'top-right' | 'bottom-right' | 'left-outside';
}

interface GuideStep {
  id: string;
  number: string;
  tabName: string;
  tabRoute: string;
  title: string;
  subtitle: string;
  whenToUse: string;
  icon: ComponentType<{ className?: string }>;
  accent: string;
  kind?: 'screenshot' | 'engine-diagram';
  image: string;
  imageAlt: string;
  caption: string;
  annotations: CalloutAnnotation[];
  tip: string;
}

const COLOR_STYLES: Record<
  CalloutColor,
  {
    box: string;
    boxActive: string;
    pin: string;
    listActive: string;
    badge: string;
  }
> = {
  blue: {
    box: 'border-sky-500/80 bg-transparent',
    boxActive: 'border-sky-500 bg-sky-500/10 ring-2 ring-sky-400/60',
    pin: 'bg-sky-600 text-white ring-2 ring-white dark:ring-slate-900',
    listActive: 'border-sky-300 bg-sky-50/80 dark:border-sky-500/50 dark:bg-sky-500/15',
    badge: 'bg-sky-600 text-white',
  },
  violet: {
    box: 'border-violet-500/80 bg-transparent',
    boxActive: 'border-violet-500 bg-violet-500/10 ring-2 ring-violet-400/60',
    pin: 'bg-violet-600 text-white ring-2 ring-white dark:ring-slate-900',
    listActive: 'border-violet-300 bg-violet-50/80 dark:border-violet-500/50 dark:bg-violet-500/15',
    badge: 'bg-violet-600 text-white',
  },
  emerald: {
    box: 'border-emerald-500/80 bg-transparent',
    boxActive: 'border-emerald-500 bg-emerald-500/10 ring-2 ring-emerald-400/60',
    pin: 'bg-emerald-600 text-white ring-2 ring-white dark:ring-slate-900',
    listActive: 'border-emerald-300 bg-emerald-50/80 dark:border-emerald-500/50 dark:bg-emerald-500/15',
    badge: 'bg-emerald-600 text-white',
  },
  amber: {
    box: 'border-amber-500/80 bg-transparent',
    boxActive: 'border-amber-500 bg-amber-500/10 ring-2 ring-amber-400/60',
    pin: 'bg-amber-600 text-white ring-2 ring-white dark:ring-slate-900',
    listActive: 'border-amber-300 bg-amber-50/80 dark:border-amber-500/50 dark:bg-amber-500/15',
    badge: 'bg-amber-600 text-white',
  },
};

const STEPS: GuideStep[] = [
  {
    id: 'step-upload',
    number: '01',
    tabName: 'Upload',
    tabRoute: '/upload',
    title: 'Navigate tabs & bring in your study table',
    subtitle: 'Use the top navigation tabs to move between workspace stages, drop a CSV/TSV, or launch a public sample.',
    whenToUse: 'Start here whenever you bring a new study or resume an active one — the top bar tabs are your main navigation everywhere in the app.',
    icon: Upload,
    accent: 'bg-primary-50 text-primary-600 dark:bg-primary-500/15 dark:text-primary-300',
    image: stepUploadImg,
    imageAlt: 'MetaHarmonizer Upload tab showing top navigation tabs, dropzone, public samples, and active studies',
    caption: 'Upload tab — top tabs, interactive target standard, dropzone & sample chips',
    annotations: [
      {
        num: 1,
        label: 'Top navigation tabs (how you move around)',
        detail: 'Switch anytime between Upload, Schema, Ontology, Quality, and Export (plus the Guide icon) — every decision stays synced across all tabs.',
        color: 'blue',
        box: { left: 26.43, top: 1.5, width: 39.37, height: 5.0 },
        pinPlacement: 'bottom-right',
      },
      {
        num: 2,
        label: 'Interactive target standard selector',
        detail: 'Pick your target schema up front — cBioPortal curated (default, 44 fields), cBioPortal (52), GDC (736), or cMD (71).',
        color: 'violet',
        box: { left: 3.98, top: 27.63, width: 92.03, height: 5.38 },
      },
      {
        num: 3,
        label: 'Dropzone & one-click sample chips',
        detail: 'Drop any de-identified CSV, TSV, or TXT table to configure & preview it, or click a sample chip below to test the real pipeline immediately.',
        color: 'emerald',
        box: { left: 3.98, top: 34.25, width: 92.03, height: 23.13 },
      },
      {
        num: 4,
        label: 'Active studies worklist',
        detail: 'Filter and jump straight back into Schema, Ontology, or Export for any study already in your workspace.',
        color: 'amber',
        box: { left: 2.34, top: 61.5, width: 95.31, height: 7.25 },
      },
    ],
    tip: 'Click “Run sample” on CPTAC Pan-Cancer Clinical Sample to populate every tab with real harmonized data in seconds.',
  },
  {
    id: 'step-configure',
    number: '02',
    tabName: 'Configure',
    tabRoute: '/upload',
    title: 'Choose options & preview before running',
    subtitle: 'Right after selecting a file, pick run mode, target standard, optional ontology columns, and verify parsed rows.',
    whenToUse: 'Appears automatically right after you drop or choose a CSV/TSV on the Upload tab — review settings before clicking Run harmonization.',
    icon: SlidersHorizontal,
    accent: 'bg-indigo-50 text-indigo-600 dark:bg-indigo-500/15 dark:text-indigo-300',
    image: stepConfigureImg,
    imageAlt: 'Post-upload configure view showing Run harmonization bar, run mode, target standard selector, ontology columns filter, and file preview',
    caption: 'After selecting a file — Run mode, Target standard, Ontology columns & live preview',
    annotations: [
      {
        num: 1,
        label: 'Top navigation tabs',
        detail: 'Still anchored at the top so you can switch back to an existing study or open Guide anytime.',
        color: 'blue',
        box: { left: 26.43, top: 1.5, width: 39.37, height: 5.0 },
        pinPlacement: 'bottom-right',
      },
      {
        num: 2,
        label: 'Selected file bar & Run harmonization',
        detail: 'Shows file size and detected columns/rows, Replace or Clear to pick another file, and Run harmonization to start the local pipeline.',
        color: 'emerald',
        box: { left: 2.34, top: 25.0, width: 95.31, height: 8.75 },
      },
      {
        num: 3,
        label: 'Run mode, target standard & ontology columns',
        detail: 'Choose Both / Schema only / Ontology only, confirm your target schema, and optionally filter which columns run ontology matching.',
        color: 'violet',
        box: { left: 2.34, top: 35.0, width: 39.17, height: 40.5 },
      },
      {
        num: 4,
        label: 'Live file preview & Expand view',
        detail: 'Verify delimiter parsing and sample values locally in your browser before uploading; click Expand for a full-screen table modal.',
        color: 'amber',
        box: { left: 42.45, top: 35.0, width: 55.21, height: 40.5 },
      },
    ],
    tip: 'Leave “Ontology columns” blank to let MetaHarmonizer automatically resolve every ontology-backed column in your chosen target standard.',
  },
  {
    id: 'step-engine',
    number: '03',
    tabName: 'Engine',
    tabRoute: '/upload',
    title: 'How the 4-stage harmonization cascade works',
    subtitle: 'Each column stops at the first confident match — fast dictionary lookups first, embeddings only when needed, then local SapBERT ontology coding.',
    whenToUse: 'Runs automatically on this server the moment you click Run harmonization — zero cell values leave the host.',
    icon: Cpu,
    accent: 'bg-blue-50 text-blue-600 dark:bg-blue-500/15 dark:text-blue-300',
    kind: 'engine-diagram',
    image: '',
    imageAlt: 'Interactive 4-stage harmonization cascade and local ontology knowledge base diagram',
    caption: 'Live pipeline architecture — 4-stage schema cascade → offline ontology resolution',
    annotations: [
      {
        num: 1,
        label: 'Stage 1 · Exact & fuzzy dictionary',
        detail: 'Matches raw & abbreviation-expanded headers against target fields, curated Haiku aliases, and admin aliases (Exact = 1.0, RapidFuzz ≥ 92).',
        color: 'blue',
        box: { left: 0, top: 0, width: 0, height: 0 },
      },
      {
        num: 2,
        label: 'Stage 2 · Local value matching',
        detail: 'Inspects column cell values (≤ 50 distinct) with MiniLM similarity (≥ 0.85) against the target schema’s local allowed-values dictionary.',
        color: 'amber',
        box: { left: 0, top: 0, width: 0, height: 0 },
      },
      {
        num: 3,
        label: 'Stage 3 · Numeric & semantic AI',
        detail: 'Scores numeric families/units (≥ 0.6) and embeds unresolved headers via all-MiniLM-L6-v2 (≥ 0.5) against target fields and aliases.',
        color: 'emerald',
        box: { left: 0, top: 0, width: 0, height: 0 },
      },
      {
        num: 4,
        label: 'Stage 4 fallback + Offline SapBERT ontology KB',
        detail: 'Optional on-demand LLM fallback if configured; then categorical values map locally through SapBERT + FAISS (NCIt, UBERON, MONDO, EFO) to verified CURIEs.',
        color: 'violet',
        box: { left: 0, top: 0, width: 0, height: 0 },
      },
    ],
    tip: 'Matches scoring ≥ {autoAccept} auto-accept (tagged Auto); anything below {autoAccept} waits in Pending so you stay in full control of uncertain columns and values.',
  },
  {
    id: 'step-schema',
    number: '04',
    tabName: 'Schema',
    tabRoute: '/review',
    title: 'Review column mappings & add curator comments',
    subtitle: 'Matches ≥ {autoAccept} auto-accept; uncertain columns wait in Smart Review order with alternatives and notes.',
    whenToUse: 'Move here right after Upload finishes to confirm column names, override wrong fields, and leave rationale notes.',
    icon: Table2,
    accent: 'bg-sky-50 text-sky-600 dark:bg-sky-500/15 dark:text-sky-300',
    image: stepSchemaImg,
    imageAlt: 'Schema tab showing stage breakdown, filters, mapping rows with actions, and expanded top-5 alternatives',
    caption: 'Schema tab — stage breakdown, filters, provenance badges & column context',
    annotations: [
      {
        num: 1,
        label: 'Stage breakdown bar',
        detail: 'Shows how many columns resolved in S1 Dict/Fuzzy, S2 Value matching, or S3 Semantic embeddings.',
        color: 'blue',
        box: { left: 2.34, top: 30.5, width: 95.31, height: 11.0 },
      },
      {
        num: 2,
        label: 'Filters, Smart Order & search',
        detail: 'Slice by stage or Pending/Accepted/Rejected status, group look-alikes for batch approval, or press / to search.',
        color: 'violet',
        box: { left: 2.34, top: 43.0, width: 95.31, height: 7.5 },
      },
      {
        num: 3,
        label: 'Actions, Edit & curator comments',
        detail: 'Click ✓ Accept, ✕ Reject, or the pencil Edit button (key e) to pick another field and add a curator note/comment — notes save to the Audit Trail and export in SSSOM TSV.',
        color: 'emerald',
        box: { left: 2.42, top: 62.0, width: 95.16, height: 5.6 },
      },
      {
        num: 4,
        label: 'Top-5 alternatives & real cell values',
        detail: 'Expand any row (Enter) to inspect real values from your CSV alongside ranked alternative fields with one-click Apply.',
        color: 'amber',
        box: { left: 2.42, top: 67.9, width: 95.16, height: 26.8 },
      },
    ],
    tip: 'Accepting, rejecting, or editing a column automatically syncs the Ontology tab — and signed-in curators’ decisions are remembered per target schema.',
  },
  {
    id: 'step-ontology',
    number: '05',
    tabName: 'Ontology',
    tabRoute: '/ontology',
    title: 'Curate standardized ontology terms & CURIEs',
    subtitle: 'Categorical values map locally against NCIt, UBERON, MONDO, and EFO corpora with verified codes.',
    whenToUse: 'Switch to Ontology after Schema to approve pending terms (< {autoAccept}) or search local corpora for exact CURIEs.',
    icon: OntologyIcon,
    accent: 'bg-teal-50 text-teal-600 dark:bg-teal-500/15 dark:text-teal-300',
    image: stepOntologyImg,
    imageAlt: 'Ontology tab showing progress KPIs, resolved values preview, status filters, and grouped ontology terms with CURIEs',
    caption: 'Ontology tab — field-grouped terms, verified CURIEs & rewrite preview',
    annotations: [
      {
        num: 1,
        label: 'Value curation KPIs',
        detail: 'Track mapped values, pending review count, accepted rewrites, and values needing manual lookup.',
        color: 'blue',
        box: { left: 2.34, top: 22.5, width: 95.31, height: 9.25 },
      },
      {
        num: 2,
        label: 'Resolved values preview',
        detail: 'Expand to review every raw → canonical replacement that will rewrite cells when you export.',
        color: 'emerald',
        box: { left: 2.34, top: 34.25, width: 95.31, height: 6.25 },
      },
      {
        num: 3,
        label: 'Status filter pills',
        detail: 'Click Pending to clear low-confidence suggestions fast — unconfirmed suggestions never overwrite exported cells.',
        color: 'amber',
        box: { left: 2.34, top: 43.0, width: 39.2, height: 5.5 },
      },
      {
        num: 4,
        label: 'Field-grouped terms & verified CURIEs',
        detail: 'Verify raw → canonical label + CURIE (e.g. UBERON:0002048, NCIT:C3512), or click the pencil icon to search all installed local corpora.',
        color: 'violet',
        box: { left: 2.34, top: 51.25, width: 95.31, height: 21.88 },
      },
    ],
    tip: 'Only accepted ontology terms populate curated_<field> and curated_<field>_ontology_term_id on export; unconfirmed rows safely write NA.',
  },
  {
    id: 'step-quality',
    number: '06',
    tabName: 'Quality',
    tabRoute: '/quality',
    title: 'Check readiness & jump back across tabs',
    subtitle: 'Audit study coverage, confidence bands, and unresolved columns — then hop straight to what needs fixing.',
    whenToUse: 'Check Quality before exporting to spot pending columns, verify confidence distribution, or score against ground truth.',
    icon: BarChart3,
    accent: 'bg-violet-50 text-violet-600 dark:bg-violet-500/15 dark:text-violet-300',
    image: stepQualityImg,
    imageAlt: 'Quality tab showing top navigation bar, readiness checklist, coverage KPIs, and confidence charts',
    caption: 'Quality tab — cross-tab navigation, readiness gate & confidence diagnostics',
    annotations: [
      {
        num: 1,
        label: 'Top tab switcher (move freely)',
        detail: 'Jump between Upload, Schema, Ontology, Quality, and Export at any time without losing progress on your study.',
        color: 'blue',
        box: { left: 26.43, top: 1.5, width: 39.37, height: 5.0 },
        pinPlacement: 'bottom-right',
      },
      {
        num: 2,
        label: 'Export readiness gate & one-click Fix',
        detail: 'Shows whether pending columns remain; click “Review pending →” or “Fix” to jump straight back to the Schema tab.',
        color: 'amber',
        box: { left: 2.34, top: 22.5, width: 95.31, height: 19.88 },
      },
      {
        num: 3,
        label: 'Coverage & confidence KPIs',
        detail: 'Click any tile (Columns, Coverage, Needs review) to jump straight into the filtered review table.',
        color: 'emerald',
        box: { left: 2.34, top: 44.88, width: 95.31, height: 13.75 },
      },
      {
        num: 4,
        label: 'Confidence, stage & lowest-score queue',
        detail: 'Inspect score bands, which pipeline stages solved each column, and the lowest-confidence pending items.',
        color: 'violet',
        box: { left: 2.34, top: 61.12, width: 95.31, height: 34.0 },
      },
    ],
    tip: 'Use the Quality tab as your pre-flight checklist: once every check turns green, switch straight to Export.',
  },
  {
    id: 'step-preview',
    number: '07',
    tabName: 'Preview',
    tabRoute: '/export',
    title: 'Preview cell diffs before exporting',
    subtitle: 'Compare original vs. harmonized headers and cells side-by-side and filter by changed rows or columns.',
    whenToUse: 'Open Export → Preview changes to audit every renamed column and ontology rewrite without triggering an export.',
    icon: FileDiff,
    accent: 'bg-cyan-50 text-cyan-600 dark:bg-cyan-500/15 dark:text-cyan-300',
    image: stepExportImg,
    imageAlt: 'Export Preview tab showing Downloads/Preview switcher, summary tiles, Columns picker, and cell-level diff table',
    caption: 'Export → Preview changes — summary tiles, Columns filter & cell diff grid',
    annotations: [
      {
        num: 1,
        label: 'Downloads & Preview switcher',
        detail: 'Switch anytime between the read-only diff preview and the Downloads tab.',
        color: 'blue',
        box: { left: 4.84, top: 22.5, width: 23.35, height: 5.75 },
      },
      {
        num: 2,
        label: 'Change summary tiles',
        detail: 'Verify exact row preservation, curated 4-column expansion per ontology field, renamed headers, and changed-cell counts.',
        color: 'emerald',
        box: { left: 4.84, top: 35.25, width: 90.31, height: 12.75 },
      },
      {
        num: 3,
        label: 'Changed-rows filter & Columns picker',
        detail: 'Toggle “Changed rows only” or open Columns to pick All, Changed-only, or search specific fields cleanly.',
        color: 'amber',
        box: { left: 4.92, top: 72.5, width: 90.16, height: 7.7 },
      },
      {
        num: 4,
        label: 'Side-by-side cell diff grid',
        detail: 'Renamed headers and rewritten values display your uploaded text struck through beside the curated ontology term and CURIE.',
        color: 'violet',
        box: { left: 4.92, top: 80.5, width: 90.16, height: 14.6 },
      },
    ],
    tip: 'Previewing changes is 100% read-only and never marks a study as exported — explore freely before downloading.',
  },
  {
    id: 'step-downloads',
    number: '08',
    tabName: 'Downloads',
    tabRoute: '/export',
    title: 'Download harmonized data, standards & provenance',
    subtitle: 'Pick the exact output format your downstream analysis, repository submission, or audit pipeline expects.',
    whenToUse: 'Finish on Export → Downloads to pull clean tabular data, cBioPortal study bundles, FAIR SSSOM tables, or ML training corpora.',
    icon: Download,
    accent: 'bg-emerald-50 text-emerald-600 dark:bg-emerald-500/15 dark:text-emerald-300',
    image: stepDownloadsImg,
    imageAlt: 'Export Downloads tab showing Harmonized CSV, cBioPortal Format, cBioPortal Study ZIP, SSSOM TSV, Mapping Report JSON, and Labeled Dataset',
    caption: 'Export → Downloads — all 6 export formats & what each delivers',
    annotations: [
      {
        num: 1,
        label: 'Downloads / Preview switcher',
        detail: 'Jump back to Preview changes anytime if you want to double-check a cell rewrite before downloading.',
        color: 'blue',
        box: { left: 4.84, top: 22.5, width: 23.35, height: 5.75 },
      },
      {
        num: 2,
        label: 'Harmonized data (CSV, cBioPortal TSV & Study ZIP)',
        detail: 'Harmonized CSV gives renamed headers + 4 curated ontology columns per field; cBioPortal TSV/ZIP packs meta + clinical files ready for validateData.py.',
        color: 'emerald',
        box: { left: 4.84, top: 33.0, width: 90.31, height: 17.63 },
      },
      {
        num: 3,
        label: 'SSSOM 1.0 TSV & Mapping Report JSON',
        detail: 'SSSOM TSV exports FAIR CURIE mappings, SEMAPV justifications, and curator notes; Mapping Report JSON records the full decision & engine provenance audit.',
        color: 'violet',
        box: { left: 4.84, top: 55.38, width: 60.0, height: 21.63 },
      },
      {
        num: 4,
        label: 'Labeled dataset (CSV / JSONL)',
        detail: 'Exports accepted schema & ontology pairs tagged with decision_source (human, personal_rule, shared_rule, engine_auto) and ontology snapshot — toggle Human-confirmed only for clean evaluation.',
        color: 'amber',
        box: { left: 65.47, top: 55.38, width: 29.69, height: 21.63 },
      },
    ],
    tip: 'Use Harmonized CSV for R/Python analysis, cBioPortal Study ZIP for portal import, and SSSOM TSV + Mapping Report JSON for paper reproducibility supplements.',
  },
];

const ENGINE_NODES = [
  {
    num: 1,
    stage: 'S1',
    title: 'Exact & Fuzzy Dictionary',
    metric: 'Exact 1.0 · Fuzzy ≥ 92',
    detail: 'Target fields + Haiku aliases + admin custom aliases + abbreviation expansion',
    badge: 'Local · Instant',
    color: 'blue' as CalloutColor,
    stopNote: 'Match found → stop cascade',
  },
  {
    num: 2,
    stage: 'S2',
    title: 'Cell-Value Matching',
    metric: 'MiniLM ≥ 0.85 · ≥ 20% cov',
    detail: 'Compares column values against local schema allowed-values dictionary (NCI web API off by default)',
    badge: 'Local · Value-aware',
    color: 'amber' as CalloutColor,
    stopNote: 'Match found → stop cascade',
  },
  {
    num: 3,
    stage: 'S3',
    title: 'Numeric & Semantic AI',
    metric: 'Numeric ≥ 0.6 · MiniLM ≥ 0.5',
    detail: 'Detects numeric ranges/units, then matches header meaning with all-MiniLM-L6-v2 embeddings',
    badge: 'Local · Neural',
    color: 'emerald' as CalloutColor,
    stopNote: 'Best candidate scored',
  },
  {
    num: 4,
    stage: 'S4 + KB',
    title: 'Optional LLM Fallback → Offline Ontology KB',
    metric: 'SapBERT + FAISS · Auto ≥ {autoAccept}',
    detail: 'Optional on-demand LLM rematch (when configured); categorical values resolve locally against NCIt, UBERON, MONDO & EFO corpora',
    badge: 'Offline FAISS/SQLite',
    color: 'violet' as CalloutColor,
    stopNote: 'Verified CURIEs → Review queue',
  },
];

function EngineCascadeDiagram({
  activeNum,
  onHoverNum,
}: {
  activeNum: number | null;
  onHoverNum: (num: number | null) => void;
}) {
  const autoAccept = useAutoAcceptThreshold();
  return (
    <div className="bg-slate-50/90 p-3 dark:bg-slate-900/70">
      {/* Top input banner */}
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200/90 bg-white px-3 py-1.5 text-xs shadow-2xs dark:border-slate-800 dark:bg-slate-900">
        <span className="inline-flex items-center gap-2 font-semibold text-slate-800 dark:text-slate-100">
          <Database className="h-3.5 w-3.5 text-primary-600 dark:text-primary-400" />
          Uploaded CSV / TSV columns &amp; cell values
        </span>
        <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2 py-0.5 text-[10px] font-semibold text-emerald-700 dark:bg-emerald-500/15 dark:text-emerald-300">
          <Lock className="h-2.5 w-2.5" />
          100% local execution
        </span>
      </div>

      {/* Interactive 4-stage vertical flow */}
      <div className="space-y-1">
        {ENGINE_NODES.map((node, idx) => {
          const style = COLOR_STYLES[node.color];
          const isActive = activeNum === node.num;
          const isDimmed = activeNum !== null && !isActive;
          return (
            <div key={node.num}>
              <div
                onMouseEnter={() => onHoverNum(node.num)}
                onMouseLeave={() => onHoverNum(null)}
                onClick={() => onHoverNum(isActive ? null : node.num)}
                className={`relative cursor-pointer rounded-xl border bg-white px-3 py-2 transition-all duration-150 dark:bg-slate-900 ${
                  isDimmed ? 'opacity-35' : 'opacity-100'
                } ${
                  isActive
                    ? style.listActive
                    : 'border-slate-200/90 hover:border-slate-300 dark:border-slate-800 dark:hover:border-slate-700'
                }`}
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="flex items-start gap-2">
                    <span
                      className={`mt-0.5 grid h-4.5 w-4.5 shrink-0 place-items-center rounded-full text-[10px] font-bold ${style.badge}`}
                    >
                      {node.num}
                    </span>
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="font-mono text-[10px] font-bold uppercase text-slate-400">
                          {node.stage}
                        </span>
                        <p className="text-xs font-bold text-slate-900 dark:text-slate-100">
                          {node.title}
                        </p>
                      </div>
                      <p className="mt-0.5 text-[11px] leading-snug text-slate-500 dark:text-slate-400">
                        {node.detail}
                      </p>
                    </div>
                  </div>
                  <div className="flex shrink-0 flex-col items-end gap-0.5">
                    <span className="rounded-md bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-slate-600 dark:bg-slate-800 dark:text-slate-300">
                      {withAutoAccept(node.metric, autoAccept)}
                    </span>
                    <span className="text-[10px] font-medium text-slate-400 dark:text-slate-500">
                      {node.badge}
                    </span>
                  </div>
                </div>
              </div>

              {idx < ENGINE_NODES.length - 1 && (
                <div className="flex items-center justify-between px-5 py-0.5 text-[10px] text-slate-400 dark:text-slate-500">
                  <span className="inline-flex items-center gap-1">
                    <ArrowDown className="h-2.5 w-2.5 text-slate-300 dark:text-slate-600" />
                    Unmatched columns fall through
                  </span>
                  <span className="hidden sm:inline">{node.stopNote}</span>
                </div>
              )}
            </div>
          );
        })}
      </div>

      {/* Bottom output strip */}
      <div className="mt-2 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-primary-200/70 bg-primary-50/60 px-3 py-1.5 text-[11px] text-primary-900 dark:border-primary-500/25 dark:bg-primary-500/10 dark:text-primary-200">
        <span className="font-semibold">Output → Schema &amp; Ontology Review Queues</span>
        <span className="font-mono text-[10px]">
          {withAutoAccept('≥ {autoAccept} Auto-accepted · < {autoAccept} Pending review', autoAccept)}
        </span>
      </div>
    </div>
  );
}

function AnnotatedScreenshot({
  step,
  activeNum,
  onHoverNum,
  images = [step],
}: {
  step: GuideStep;
  activeNum: number | null;
  onHoverNum: (num: number | null) => void;
  /** Screenshots to keep mounted; only `step`'s is visible. Switching steps then
   *  shows an already-decoded image instead of a new one that paints late. */
  images?: GuideStep[];
}) {
  return (
    <div className="bg-slate-100/80 p-2 dark:bg-slate-800/60">
      <div className="relative select-none rounded-lg shadow-2xs">
        {images.map((s) => (
          <img
            key={s.id}
            src={s.image}
            alt={s.imageAlt}
            width={1280}
            height={800}
            decoding="sync"
            fetchPriority={s.id === 'step-upload' ? 'high' : 'auto'}
            className={
              s.id === step.id
                ? 'block h-auto w-full rounded-lg'
                : 'invisible absolute inset-0 h-full w-full rounded-lg'
            }
          />
        ))}
        {step.annotations.map((ann) => {
          const style = COLOR_STYLES[ann.color];
          const isActive = activeNum === ann.num;
          const isDimmed = activeNum !== null && !isActive;
          const placement =
            ann.pinPlacement ?? (ann.box.top < 10 ? 'bottom-right' : 'top-right');
          const pinPos =
            placement === 'bottom-right'
              ? '-bottom-2 -right-2'
              : placement === 'left-outside'
                ? '-left-2 top-1/2 -translate-y-1/2'
                : '-top-2 -right-2';
          return (
            <div
              key={`${step.id}-${ann.num}`}
              onMouseEnter={() => onHoverNum(ann.num)}
              onMouseLeave={() => onHoverNum(null)}
              style={{
                left: `${ann.box.left}%`,
                top: `${ann.box.top}%`,
                width: `${ann.box.width}%`,
                height: `${ann.box.height}%`,
              }}
              className={`absolute rounded-md border transition-all duration-150 ${
                isDimmed ? 'opacity-20' : 'opacity-100'
              } ${
                isActive ? style.boxActive : style.box
              }`}
              title={`${ann.num}. ${ann.label}`}
            >
              <span
                className={`absolute ${pinPos} grid h-4 w-4 place-items-center rounded-full text-[9px] font-bold leading-none shadow-2xs transition-transform ${
                  style.pin
                } ${isActive ? 'scale-110' : ''}`}
              >
                {ann.num}
              </span>
            </div>
          );
        })}
      </div>
    </div>
  );
}

export default function GuidePage() {
  const { isAuthenticated } = useAuth();
  const { data: serverConfig } = useServerConfig();
  const tour = useTour();
  const autoAccept = useAutoAcceptThreshold();
  const reduceMotion = useReducedMotion();
  const trackRef = useRef<HTMLDivElement>(null);
  const [activeIndex, setActiveIndex] = useState(0);
  const [hoveredNum, setHoveredNum] = useState<number | null>(null);
  const [zoomedStep, setZoomedStep] = useState<GuideStep | null>(null);
  const [mountedImageIds, setMountedImageIds] = useState<ReadonlySet<string>>(() => new Set());
  const activeIndexRef = useRef(0);
  const zoomButtonRef = useRef<HTMLButtonElement>(null);
  // Set while smooth-scrolling to a clicked step, so the spy skips the steps it passes.
  const scrollLockRef = useRef<ScrollLock | null>(null);

  // GPU-driven scroll progress (zero React re-renders per scroll pixel).
  const { scrollYProgress } = useScroll({
    target: trackRef,
    offset: ['start start', 'end end'],
  });
  const smoothRailProgress = useSpring(scrollYProgress, {
    stiffness: 320,
    damping: 36,
    restDelta: 0.001,
  });

  // Screenshots stay mounted once shown. The next one is mounted (hidden) only
  // after idle so Step 01 LCP never competes with 6 off-screen images during
  // initial load.
  useEffect(() => {
    const keepMounted = (id: string) =>
      setMountedImageIds((ids) => (ids.has(id) ? ids : new Set(ids).add(id)));
    if (STEPS[activeIndex].image) keepMounted(STEPS[activeIndex].id);
    const next = STEPS[activeIndex + 1]?.image ? STEPS[activeIndex + 1] : STEPS[activeIndex + 2];
    if (!next?.image) return;
    const warm = () => keepMounted(next.id);
    const ric = (window as Window & { requestIdleCallback?: (cb: () => void, opts?: { timeout: number }) => number; cancelIdleCallback?: (id: number) => void });
    if (ric.requestIdleCallback) {
      const id = ric.requestIdleCallback(warm, { timeout: 1500 });
      return () => ric.cancelIdleCallback?.(id);
    }
    const timer = window.setTimeout(warm, 600);
    return () => window.clearTimeout(timer);
  }, [activeIndex]);

  const selectIndex = useCallback((nextIdx: number) => {
    const clamped = Math.max(0, Math.min(STEPS.length - 1, nextIdx));
    if (clamped !== activeIndexRef.current) {
      activeIndexRef.current = clamped;
      setActiveIndex(clamped);
      setHoveredNum(null);
    }
  }, []);

  // Only triggers a React state update when crossing into a different step.
  useEffect(() => {
    const releaseLock = () => {
      scrollLockRef.current = null;
    };
    const syncStep = () => {
      if (window.innerWidth < 1024) return;
      if (scrollLockHolds(scrollLockRef.current, window.scrollY, Date.now())) return;
      scrollLockRef.current = null;
      selectIndex(stepForProgress(scrollYProgress.get(), STEPS.length, activeIndexRef.current));
    };
    const onScrollEnd = () => {
      releaseLock();
      syncStep();
    };
    window.addEventListener('wheel', releaseLock, { passive: true });
    window.addEventListener('touchstart', releaseLock, { passive: true });
    window.addEventListener('scrollend', onScrollEnd);

    const unsub = scrollYProgress.on('change', syncStep);
    return () => {
      unsub();
      window.removeEventListener('wheel', releaseLock);
      window.removeEventListener('touchstart', releaseLock);
      window.removeEventListener('scrollend', onScrollEnd);
    };
  }, [scrollYProgress, selectIndex]);

  const goToStep = useCallback(
    (idx: number) => {
      const clamped = Math.max(0, Math.min(STEPS.length - 1, idx));
      selectIndex(clamped);
      if (window.innerWidth >= 1024 && trackRef.current) {
        const rect = trackRef.current.getBoundingClientRect();
        const trackTop = window.scrollY + rect.top;
        const scrollable = Math.max(1, rect.height - window.innerHeight);
        const targetY = trackTop + (clamped / Math.max(1, STEPS.length - 1)) * scrollable;
        // Smooth-scroll length varies by browser, so the lock lasts until the
        // target or scrollend; the timeout only covers browsers without scrollend.
        scrollLockRef.current = { targetY, until: Date.now() + 2000 };
        window.scrollTo({ top: targetY, behavior: reduceMotion ? 'auto' : 'smooth' });
      }
    },
    [selectIndex, reduceMotion],
  );

  // Keyboard step navigation (ArrowLeft/ArrowRight when no modal is open).
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      // Open overlays own the keyboard; Alt+Arrow is browser Back/Forward.
      if (zoomedStep || tour.open || e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
      if (e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement) return;
      if (e.key === 'ArrowRight') {
        e.preventDefault();
        goToStep(activeIndexRef.current + 1);
      } else if (e.key === 'ArrowLeft') {
        e.preventDefault();
        goToStep(activeIndexRef.current - 1);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [zoomedStep, tour.open, goToStep]);

  const step = STEPS[activeIndex];
  const StepIcon = step.icon;

  const content = (
    <div className="mx-auto max-w-7xl space-y-6">
      {/* Scroll-driven pinned storyboard track (1 step visible at a time on desktop) */}
      <div
        ref={trackRef}
        className="relative lg:h-[580vh]"
      >
        <div className="lg:sticky lg:top-16 lg:flex lg:min-h-[calc(100vh-6.75rem)] lg:flex-col lg:justify-center lg:py-2">
          {/* Compact top title strip inside the pinned stage */}
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2.5">
              <span className="grid h-9 w-9 shrink-0 place-items-center rounded-xl bg-primary-50 text-primary-600 dark:bg-primary-500/15 dark:text-primary-300">
                <BookOpen className="h-5 w-5" />
              </span>
              <div>
                <h1 className="text-lg font-bold tracking-tight text-slate-900 sm:text-xl dark:text-slate-100">
                  How to use MetaHarmonizer
                </h1>
                <p className="text-xs text-slate-500 dark:text-slate-400">
                  Scroll or click any vertical step to walk through each tab — one focused view at a time.
                </p>
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {isAuthenticated && (
                <button
                  type="button"
                  onClick={tour.start}
                  className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-semibold text-slate-700 shadow-2xs transition hover:border-primary-300 hover:text-primary-700 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200 dark:hover:border-primary-500/40 dark:hover:text-primary-300"
                >
                  <Sparkles className="h-3.5 w-3.5 text-primary-600 dark:text-primary-400" />
                  Quick slideshow
                </button>
              )}
              <Link
                to={isAuthenticated ? '/upload' : '/login'}
                className="inline-flex items-center gap-1.5 rounded-xl bg-primary-600 px-3 py-1.5 text-xs font-semibold text-white shadow-2xs transition hover:bg-primary-700"
              >
                <Play className="h-3.5 w-3.5" />
                {isAuthenticated
                  ? 'Open workspace'
                  : serverConfig?.anonymous_access_enabled === false
                    ? 'Sign in'
                    : 'Try without an account'}
              </Link>
            </div>
          </div>

          {/* Mobile / tablet compact horizontal step picker (< lg) */}
          <div className="mb-3 flex items-center gap-1.5 overflow-x-auto pb-1 lg:hidden">
            {STEPS.map((s, idx) => {
              const active = idx === activeIndex;
              return (
                <button
                  key={s.id}
                  type="button"
                  onClick={() => goToStep(idx)}
                  aria-current={active ? 'step' : undefined}
                  className={`flex shrink-0 items-center gap-1.5 rounded-xl border px-2.5 py-1.5 text-xs font-semibold transition ${
                    active
                      ? 'border-primary-300 bg-primary-50 text-primary-700 dark:border-primary-500/50 dark:bg-primary-500/15 dark:text-primary-200'
                      : 'border-slate-200 bg-white text-slate-600 dark:border-slate-800 dark:bg-slate-900 dark:text-slate-300'
                  }`}
                >
                  <span className="font-mono text-[10px] opacity-75">{s.number}</span>
                  <span>{s.tabName}</span>
                </button>
              );
            })}
          </div>

          {/* Main 12-col pinned single-step canvas */}
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-12 lg:items-center">
            {/* Left vertical step rail with animated timeline progress spine (desktop) */}
            <nav
              aria-label="Guide steps"
              className="hidden lg:col-span-2 lg:flex lg:flex-col lg:justify-between"
            >
              <div className="relative pl-5">
                {/* Background rail track */}
                <span
                  aria-hidden
                  className="absolute bottom-4 left-[7px] top-4 w-0.5 rounded-full bg-slate-200 dark:bg-slate-800"
                />
                {/* Smooth GPU-accelerated vertical progress spine */}
                <motion.span
                  aria-hidden
                  style={{ scaleY: smoothRailProgress }}
                  className="absolute bottom-4 left-[7px] top-4 w-0.5 origin-top rounded-full bg-linear-to-b from-primary-500 to-accent-500 will-change-transform"
                />

                <ol className="space-y-2">
                  {STEPS.map((s, idx) => {
                    const Icon = s.icon;
                    const active = idx === activeIndex;
                    const done = idx < activeIndex;
                    return (
                      <li key={s.id} className="relative">
                        {/* Node dot on spine */}
                        <span
                          aria-hidden
                          className={`absolute -left-5 top-1/2 grid h-4 w-4 -translate-y-1/2 place-items-center rounded-full border-2 transition-all duration-200 ${
                            active
                              ? 'scale-110 border-primary-600 bg-primary-600 shadow-xs shadow-primary-500/40'
                              : done
                                ? 'border-primary-500 bg-primary-100 dark:bg-primary-900'
                                : 'border-slate-300 bg-white dark:border-slate-700 dark:bg-slate-900'
                          }`}
                        >
                          {active && <span className="h-1.5 w-1.5 rounded-full bg-white" />}
                        </span>

                        <button
                          type="button"
                          onClick={() => goToStep(idx)}
                          aria-current={active ? 'step' : undefined}
                          className={`relative flex w-full items-center gap-2 rounded-xl px-2.5 py-2 text-left transition ${
                            active
                              ? 'text-primary-800 dark:text-primary-200'
                              : 'text-slate-500 hover:bg-slate-100/80 hover:text-slate-900 dark:text-slate-400 dark:hover:bg-slate-800/70 dark:hover:text-slate-100'
                          }`}
                        >
                          {active && (
                            <motion.span
                              layoutId="guide-rail-active"
                              transition={{ type: 'spring', stiffness: 380, damping: 32 }}
                              className="absolute inset-0 rounded-xl border border-primary-200/90 bg-primary-50/90 shadow-2xs dark:border-primary-500/40 dark:bg-primary-500/15"
                            />
                          )}
                          <Icon className="relative h-3.5 w-3.5 shrink-0" />
                          <span className="relative min-w-0">
                            <span className="block font-mono text-[10px] font-semibold opacity-70">
                              {s.number}
                            </span>
                            <span className="block truncate text-xs font-semibold">{s.tabName}</span>
                          </span>
                        </button>
                      </li>
                    );
                  })}
                </ol>
              </div>

              {/* Compact step counter + Prev / Next controls */}
              <div className="mt-5 flex items-center justify-between border-t border-slate-200/80 pt-3 dark:border-slate-800">
                <span className="font-mono text-[11px] font-semibold text-slate-400">
                  {step.number} / 0{STEPS.length}
                </span>
                <div className="flex items-center gap-1">
                  <button
                    type="button"
                    aria-label="Previous step"
                    disabled={activeIndex === 0}
                    onClick={() => goToStep(activeIndex - 1)}
                    className="grid h-7 w-7 place-items-center rounded-lg border border-slate-200 bg-white text-slate-600 transition hover:bg-slate-50 disabled:opacity-35 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-300"
                  >
                    <ChevronUp className="h-3.5 w-3.5" />
                  </button>
                  <button
                    type="button"
                    aria-label="Next step"
                    disabled={activeIndex === STEPS.length - 1}
                    onClick={() => goToStep(activeIndex + 1)}
                    className="grid h-7 w-7 place-items-center rounded-lg border border-slate-200 bg-white text-slate-600 transition hover:bg-slate-50 disabled:opacity-35 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-300"
                  >
                    <ChevronDown className="h-3.5 w-3.5" />
                  </button>
                </div>
              </div>
            </nav>

            {/* Single-step card: stays mounted so a step change swaps content without a flash */}
            <div className="relative lg:col-span-10">
              <div>
                <Card className="overflow-hidden">
                  <CardBody className="grid grid-cols-1 gap-4 p-3.5 sm:p-4 lg:grid-cols-12 lg:items-center">
                    {/* Narrative & numbered callout legend (5 cols) */}
                    <div className="space-y-2.5 lg:col-span-5">
                      <div className="flex items-start gap-2.5">
                        <span className={`grid h-8.5 w-8.5 shrink-0 place-items-center rounded-xl ${step.accent}`}>
                          <StepIcon className="h-4 w-4" />
                        </span>
                        <div className="min-w-0">
                          <span className="font-mono text-[10px] font-semibold uppercase tracking-wider text-primary-600 dark:text-primary-400">
                            Step {step.number} · {step.tabName} tab
                          </span>
                          <h2 className="text-[15px] font-bold leading-snug text-slate-900 dark:text-slate-100">
                            {step.title}
                          </h2>
                          <p className="mt-0.5 text-xs leading-snug text-slate-500 dark:text-slate-400">
                            {withAutoAccept(step.subtitle, autoAccept)}
                          </p>
                        </div>
                      </div>

                      <div className="flex items-start justify-between gap-2 rounded-xl border border-slate-200/80 bg-slate-50/70 px-3 py-1.5 text-[11px] text-slate-600 dark:border-slate-800 dark:bg-slate-800/40 dark:text-slate-300">
                        <span>
                          <strong className="text-slate-900 dark:text-slate-100">When to use:</strong> {withAutoAccept(step.whenToUse, autoAccept)}
                        </span>
                        {isAuthenticated && (
                          <Link
                            to={step.tabRoute}
                            className="inline-flex shrink-0 items-center gap-1 font-semibold text-primary-600 hover:underline dark:text-primary-400"
                          >
                            Open
                            <ArrowRight className="h-3 w-3" />
                          </Link>
                        )}
                      </div>

                      <ol className="space-y-1.5">
                        {step.annotations.map((ann) => {
                          const style = COLOR_STYLES[ann.color];
                          const isActive = hoveredNum === ann.num;
                          return (
                            <li
                              key={ann.num}
                              onMouseEnter={() => setHoveredNum(ann.num)}
                              onMouseLeave={() => setHoveredNum(null)}
                              onClick={() => setHoveredNum(isActive ? null : ann.num)}
                              className={`flex cursor-pointer items-start gap-2 rounded-xl border px-2.5 py-1.5 text-xs transition-colors duration-150 ${
                                isActive
                                  ? style.listActive
                                  : 'border-slate-200/80 bg-slate-50/50 hover:border-slate-300 dark:border-slate-800 dark:bg-slate-800/30 dark:hover:border-slate-700'
                              }`}
                            >
                              <span
                                className={`mt-0.5 grid h-4.5 w-4.5 shrink-0 place-items-center rounded-full text-[10px] font-bold ${style.badge}`}
                              >
                                {ann.num}
                              </span>
                              <div className="min-w-0">
                                <p className="font-semibold text-slate-900 dark:text-slate-100">{ann.label}</p>
                                <p className="mt-0.5 text-[11px] leading-snug text-slate-600 dark:text-slate-300">
                                  {ann.detail}
                                </p>
                              </div>
                            </li>
                          );
                        })}
                      </ol>

                      <div className="flex items-center justify-between gap-2 rounded-xl border border-primary-100 bg-primary-50/50 px-3 py-1.5 text-[11px] text-primary-900 dark:border-primary-500/20 dark:bg-primary-500/10 dark:text-primary-200">
                        <span>
                          <strong>Tip:</strong> {withAutoAccept(step.tip, autoAccept)}
                        </span>
                      </div>
                    </div>

                    {/* Annotated real screenshot or interactive engine diagram (7 cols) */}
                    <div className="lg:col-span-7">
                      <div className="overflow-hidden rounded-xl border border-slate-200 bg-slate-100 shadow-sm dark:border-slate-700 dark:bg-slate-800">
                        <div className="flex items-center justify-between border-b border-slate-200/80 bg-slate-50 px-3 py-1.5 dark:border-slate-700 dark:bg-slate-800/80">
                          <div className="flex min-w-0 items-center gap-1.5">
                            <span className="h-2 w-2 shrink-0 rounded-full bg-rose-300" />
                            <span className="h-2 w-2 shrink-0 rounded-full bg-amber-300" />
                            <span className="h-2 w-2 shrink-0 rounded-full bg-emerald-300" />
                            <span className="ml-2 truncate text-[11px] font-medium text-slate-500 dark:text-slate-400">
                              {step.caption}
                            </span>
                          </div>
                          {step.kind !== 'engine-diagram' && (
                            <button
                              ref={zoomButtonRef}
                              type="button"
                              onClick={() => setZoomedStep(step)}
                              className="inline-flex shrink-0 items-center gap-1 rounded-lg px-2 py-0.5 text-[11px] font-medium text-slate-500 transition hover:bg-slate-200/70 hover:text-primary-700 dark:text-slate-400 dark:hover:bg-slate-700 dark:hover:text-primary-300"
                              title="Open full-size annotated screenshot"
                            >
                              <ZoomIn className="h-3.5 w-3.5" />
                              Zoom
                            </button>
                          )}
                        </div>
                        {step.kind === 'engine-diagram' && (
                          <EngineCascadeDiagram
                            activeNum={hoveredNum}
                            onHoverNum={setHoveredNum}
                          />
                        )}
                        <div hidden={step.kind === 'engine-diagram'}>
                          <AnnotatedScreenshot
                            step={step}
                            images={STEPS.filter((s) => s.image && (s.id === step.id || mountedImageIds.has(s.id)))}
                            activeNum={hoveredNum}
                            onHoverNum={setHoveredNum}
                          />
                        </div>
                      </div>

                      {/* Subtle scroll / next-step hint */}
                      <div className="mt-2 flex items-center justify-between text-[11px] text-slate-400 dark:text-slate-500">
                        <span className="hidden items-center gap-1 lg:inline-flex">
                          {activeIndex < STEPS.length - 1 ? (
                            <>
                              <ArrowDown className="h-3 w-3 animate-bounce motion-reduce:animate-none" />
                              Scroll down for Step {STEPS[activeIndex + 1].number} ({STEPS[activeIndex + 1].tabName})
                            </>
                          ) : (
                            'Scroll down for badges & keyboard shortcuts'
                          )}
                        </span>
                        <div className="ml-auto flex items-center gap-2 lg:hidden">
                          <button
                            type="button"
                            disabled={activeIndex === 0}
                            onClick={() => goToStep(activeIndex - 1)}
                            className="rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 disabled:opacity-40 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200"
                          >
                            Prev
                          </button>
                          <button
                            type="button"
                            disabled={activeIndex === STEPS.length - 1}
                            onClick={() => goToStep(activeIndex + 1)}
                            className="rounded-lg bg-primary-600 px-2.5 py-1 text-xs font-semibold text-white disabled:opacity-40"
                          >
                            Next
                          </button>
                        </div>
                      </div>
                    </div>
                  </CardBody>
                </Card>
              </div>
            </div>
          </div>
        </div>
      </div>

      {/* Target standards decision guide cleanly separated below the stage */}
      <Card>
        <CardBody className="space-y-3 p-4 sm:p-5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-sm font-bold text-slate-900 dark:text-slate-100">
                Which target standard should I choose?
              </h3>
              <p className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">
                Pick the standard that matches your study domain — learned curation rules stay scoped per standard so decisions never collide across schemas.
              </p>
            </div>
            <span className="rounded-lg bg-slate-100 px-2.5 py-1 font-mono text-[11px] font-medium text-slate-600 dark:bg-slate-800 dark:text-slate-300">
              4 installed standards
            </span>
          </div>
          <div className="grid gap-3 md:grid-cols-2">
            {TARGET_SCHEMA_GUIDES.map((g) => (
              <div
                key={g.key}
                className="rounded-xl border border-slate-200/80 bg-slate-50/50 p-3.5 dark:border-slate-800 dark:bg-slate-800/30"
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <p className="text-xs font-bold text-slate-900 dark:text-slate-100">{g.shortName}</p>
                      {g.badge && (
                        <span className="rounded-full bg-primary-100 px-2 py-0.5 text-[10px] font-semibold text-primary-700 dark:bg-primary-500/20 dark:text-primary-300">
                          {g.badge}
                        </span>
                      )}
                    </div>
                    <p className="mt-0.5 text-[11px] text-slate-500 dark:text-slate-400">{g.domain}</p>
                  </div>
                  <span className="shrink-0 rounded-md bg-white px-2 py-0.5 font-mono text-[10px] font-semibold text-slate-600 ring-1 ring-slate-200 dark:bg-slate-900 dark:text-slate-300 dark:ring-slate-700">
                    {g.defaultFields} fields
                  </span>
                </div>
                <p className="mt-1.5 font-mono text-[10px] text-slate-500 dark:text-slate-400">
                  {g.namingStyle}
                </p>
                <p className="mt-1.5 text-xs leading-relaxed text-slate-600 dark:text-slate-300">
                  <strong className="text-slate-900 dark:text-slate-100">When to use:</strong> {g.whenToUse}
                </p>
                <p className="mt-1 text-[11px] leading-snug text-slate-500 dark:text-slate-400">
                  <strong className="text-slate-700 dark:text-slate-300">Difference:</strong> {g.difference}
                </p>
                <p className="mt-1 text-[11px] text-slate-500 dark:text-slate-400">
                  <strong className="text-slate-700 dark:text-slate-300">Ontology:</strong> {g.ontologyCoverage}
                </p>
              </div>
            ))}
          </div>
        </CardBody>
      </Card>

      {/* Reference legend cleanly separated below the scrollytelling stage */}
      <div className="grid gap-4 pb-2 md:grid-cols-3">
        <Card>
          <CardBody className="space-y-3 p-4">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-500 dark:text-slate-400">
              Matching stages
            </h3>
            <ul className="space-y-2 text-xs text-slate-600 dark:text-slate-300">
              <li className="flex items-center gap-2">
                <span className="rounded-md bg-blue-50 px-2 py-0.5 font-semibold text-blue-700 dark:bg-blue-500/15 dark:text-blue-300">S1 Dict/Fuzzy</span>
                <span>Exact or close header / alias match</span>
              </li>
              <li className="flex items-center gap-2">
                <span className="rounded-md bg-amber-50 px-2 py-0.5 font-semibold text-amber-700 dark:bg-amber-500/15 dark:text-amber-300">S2 Value</span>
                <span>Inferred from the column&apos;s cell values</span>
              </li>
              <li className="flex items-center gap-2">
                <span className="rounded-md bg-teal-50 px-2 py-0.5 font-semibold text-teal-700 dark:bg-teal-500/15 dark:text-teal-300">S3 Semantic</span>
                <span>Embedding similarity (MiniLM) or numeric units</span>
              </li>
            </ul>
          </CardBody>
        </Card>

        <Card>
          <CardBody className="space-y-3 p-4">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-500 dark:text-slate-400">
              Confidence, provenance &amp; notes
            </h3>
            <ul className="space-y-2 text-xs text-slate-600 dark:text-slate-300">
              <li className="flex items-center gap-2">
                <span className="rounded-full bg-emerald-50 px-2 py-0.5 font-semibold text-emerald-700 dark:bg-emerald-500/15 dark:text-emerald-300">{withAutoAccept('≥ {autoAccept} Auto', autoAccept)}</span>
                <span>Auto-accepted; still editable anytime</span>
              </li>
              <li className="flex items-center gap-2">
                <span className="rounded-full bg-amber-50 px-2 py-0.5 font-semibold text-amber-700 dark:bg-amber-500/15 dark:text-amber-300">{withAutoAccept('< {autoAccept} Pending', autoAccept)}</span>
                <span>Queued for human review before rewriting</span>
              </li>
              <li className="flex items-start gap-2">
                <span className="inline-flex shrink-0 items-center gap-1 rounded-full bg-slate-100 px-2 py-0.5 font-semibold text-slate-700 dark:bg-slate-800 dark:text-slate-200">
                  <MessageSquarePlus className="h-3 w-3" />
                  Notes
                </span>
                <span>Comments added during Edit appear in Audit JSON &amp; SSSOM exports</span>
              </li>
            </ul>
          </CardBody>
        </Card>

        <Card>
          <CardBody className="space-y-3 p-4">
            <div className="flex items-center gap-1.5 text-slate-500 dark:text-slate-400">
              <Keyboard className="h-3.5 w-3.5" />
              <h3 className="text-xs font-semibold uppercase tracking-wider">Review shortcuts</h3>
            </div>
            <div className="grid grid-cols-2 gap-1.5 text-xs text-slate-600 dark:text-slate-300">
              <span><kbd className="kbd">j</kbd> / <kbd className="kbd">k</kbd> Move row</span>
              <span><kbd className="kbd">a</kbd> Accept</span>
              <span><kbd className="kbd">r</kbd> Reject</span>
              <span><kbd className="kbd">e</kbd> Edit &amp; note</span>
              <span><kbd className="kbd">Enter</kbd> Expand</span>
              <span><kbd className="kbd">/</kbd> Search</span>
            </div>
            <div className="flex items-center justify-between border-t border-slate-100 pt-2 text-xs dark:border-slate-800">
              <Link to="/about" className="inline-flex items-center gap-1 font-medium text-primary-600 hover:underline dark:text-primary-400">
                <ShieldCheck className="h-3.5 w-3.5" />
                Privacy &amp; data handling
              </Link>
              <a
                href="https://github.com/sehyunohlab/MetaHarmonizerApp/blob/main/docs/curator-guide.md"
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 text-slate-500 hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-100"
              >
                Full docs
                <ExternalLink className="h-3 w-3" />
              </a>
            </div>
          </CardBody>
        </Card>
      </div>

      {/* Lightbox zoom modal with interactive numbered highlights */}
      {zoomedStep && (
        <Dialog.Root open onOpenChange={(open) => !open && setZoomedStep(null)}>
          <Dialog.Portal>
            <Dialog.Overlay className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/75 p-4 backdrop-blur-xs animate-fade-in-fast">
              <Dialog.Content
                onCloseAutoFocus={(e) => {
                  e.preventDefault();
                  zoomButtonRef.current?.focus();
                }}
                className="w-full max-w-6xl animate-pop-in overflow-hidden rounded-2xl border border-slate-700 bg-white shadow-2xl focus:outline-hidden dark:bg-slate-900"
              >
                <div className="flex items-center justify-between gap-3 border-b border-slate-200 px-4 py-2.5 dark:border-slate-800">
                  <Dialog.Title className="text-xs font-semibold text-slate-700 dark:text-slate-200">
                    Step {zoomedStep.number} ({zoomedStep.tabName} tab) — {zoomedStep.caption}
                  </Dialog.Title>
                  <button
                    type="button"
                    onClick={() => setZoomedStep(null)}
                    aria-label="Close zoomed screenshot"
                    className="grid h-8 w-8 place-items-center rounded-lg text-slate-400 hover:bg-slate-100 hover:text-slate-700 dark:hover:bg-slate-800 dark:hover:text-slate-200"
                  >
                    <X className="h-4 w-4" />
                  </button>
                </div>
                <div className="max-h-[82vh] overflow-auto bg-slate-50 p-3 dark:bg-slate-950">
                  <AnnotatedScreenshot
                    step={zoomedStep}
                    activeNum={hoveredNum}
                    onHoverNum={setHoveredNum}
                  />
                  <div className="mt-3 grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
                    {zoomedStep.annotations.map((ann) => {
                      const style = COLOR_STYLES[ann.color];
                      return (
                        <div
                          key={ann.num}
                          onMouseEnter={() => setHoveredNum(ann.num)}
                          onMouseLeave={() => setHoveredNum(null)}
                          className="flex cursor-pointer items-start gap-2 rounded-xl border border-slate-200 bg-white p-2.5 text-xs dark:border-slate-800 dark:bg-slate-900"
                        >
                          <span className={`grid h-5 w-5 shrink-0 place-items-center rounded-full text-[11px] font-bold ${style.badge}`}>
                            {ann.num}
                          </span>
                          <div className="min-w-0">
                            <p className="font-semibold text-slate-900 dark:text-slate-100">{ann.label}</p>
                            <p className="mt-0.5 text-[11px] text-slate-500 dark:text-slate-400">{ann.detail}</p>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>
              </Dialog.Content>
            </Dialog.Overlay>
          </Dialog.Portal>
        </Dialog.Root>
      )}
    </div>
  );

  if (isAuthenticated) {
    return content;
  }

  return (
    <div className="flex min-h-screen flex-col overflow-x-clip bg-slate-50 dark:bg-slate-950">
      <header className="sticky top-0 z-40 border-b border-slate-200 bg-white/80 backdrop-blur-md dark:border-slate-800 dark:bg-slate-900/80">
        <div className="mx-auto flex h-14 max-w-6xl items-center justify-between gap-2 px-3 sm:h-16 sm:gap-4 sm:px-6">
          <Brand />
          <div className="flex shrink-0 items-center gap-1.5 sm:gap-2">
            <ThemeToggle />
            <Link
              to="/login"
              className="inline-flex items-center gap-1 whitespace-nowrap rounded-xl border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 transition hover:bg-slate-50 sm:px-3 sm:text-sm dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200 dark:hover:bg-slate-800"
            >
              <ArrowLeft className="h-3.5 w-3.5" />
              Sign in
            </Link>
          </div>
        </div>
      </header>
      <main className="mx-auto w-full max-w-6xl flex-1 px-4 py-5 sm:px-6">
        {content}
      </main>
      <footer className="sticky bottom-0 z-30 border-t border-slate-200/80 bg-white/90 backdrop-blur-md dark:border-slate-800/80 dark:bg-slate-900/90">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-x-4 gap-y-1 px-4 py-2 text-xs text-slate-500 sm:px-6 dark:text-slate-400">
          <span className="truncate">MetaHarmonizer · De-identified metadata only · Local server processing</span>
          <nav className="flex shrink-0 items-center gap-x-4">
            <Link to="/guide" className="font-medium transition hover:text-slate-900 dark:hover:text-slate-100">
              How to use
            </Link>
            <Link to="/about" className="font-medium transition hover:text-slate-900 dark:hover:text-slate-100">
              About &amp; Privacy
            </Link>
          </nav>
        </div>
      </footer>
    </div>
  );
}
