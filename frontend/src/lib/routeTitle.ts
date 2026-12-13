const APP_NAME = 'MetaHarmonizer';

const PAGE_TITLES: [path: string, title: string][] = [
    ['/upload', 'Upload'],
    ['/review', 'Schema review'],
    ['/ontology', 'Ontology review'],
    ['/quality', 'Quality'],
    ['/export', 'Export'],
    ['/profile', 'Profile & security'],
    ['/admin', 'Admin'],
    ['/activity', 'Activity'],
    ['/guide', 'How to use'],
    ['/about', 'About & privacy'],
    ['/login', 'Sign in'],
    ['/register', 'Create account'],
    ['/verify', 'Verify email'],
    ['/forgot', 'Forgot password'],
    ['/reset', 'Reset password'],
];

/** Document title for a route, so tabs, history and screen readers can tell pages apart. */
export function routeTitle(pathname: string): string {
    const page = PAGE_TITLES.find(([path]) => pathname === path || pathname.startsWith(`${path}/`));
    return page ? `${page[1]} · ${APP_NAME}` : APP_NAME;
}
