/** Body of the public readiness probe, served at the site root (outside /api/v1). */
export interface Readiness {
    ready: boolean;
    checks: Record<string, string>;
}

/** GET /readyz. It answers 503 with the same body when a check fails, so the
 *  body is read whatever the status. */
export async function getReadiness(): Promise<Readiness> {
    const res = await fetch('/readyz', { headers: { Accept: 'application/json' } });
    const body: unknown = await res.json().catch(() => null);
    if (!body || typeof body !== 'object' || !('checks' in body)) {
        throw new Error(`Readiness probe returned HTTP ${res.status}`);
    }
    return body as Readiness;
}
