import { useEffect, useState } from 'react';
import { timeAgo, watchTimeAgo } from '../lib/timeAgo';

/** How long ago `at` (epoch ms or an ISO date) was, e.g. "3m ago", kept
 *  current every second. */
export default function TimeAgo({ at }: { at: number | string | null | undefined }) {
    const [text, setText] = useState(() => timeAgo(at));
    useEffect(() => watchTimeAgo(at, setText), [at]);
    return <>{text}</>;
}
