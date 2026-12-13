export type ServiceTone = 'ok' | 'off' | 'error' | 'unknown';

/** Badge for the ontology knowledge base from the readiness probe's
 *  `checks.ontology_kb` ("ok", "disabled" or "error: …"). */
export function knowledgeBaseStatus(
    check: string | undefined,
    loading: boolean,
): { label: string; tone: ServiceTone } {
    if (check === 'ok') return { label: 'Active · Local', tone: 'ok' };
    if (check === 'disabled') return { label: 'Disabled', tone: 'off' };
    if (check?.startsWith('error')) return { label: 'Unavailable', tone: 'error' };
    return { label: loading ? 'Checking…' : 'Status unknown', tone: 'unknown' };
}
