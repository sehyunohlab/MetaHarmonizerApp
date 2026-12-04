import {
    createContext,
    useContext,
    useEffect,
    useMemo,
    useState,
    type ReactNode,
} from 'react';
import {
    bootstrapSession,
    login as apiLogin,
    logout as apiLogout,
    register as apiRegister,
    requestAdminAccess as apiRequestAdmin,
    startAnonymousSession,
} from '../api/auth';
import { setGuestMode } from '../api/http';
import type { Role, User } from '../api/types';

interface AuthContextValue {
    user: User | null;
    /** True until the initial refresh-on-boot resolves. */
    initializing: boolean;
    isAuthenticated: boolean;
    /** True when using an isolated ephemeral no-account guest session. */
    isGuest: boolean;
    login: (email: string, password: string, remember?: boolean) => Promise<User>;
    /**
     * Create an account. Does NOT sign in — non-bootstrap users must verify
     * their email first. Resolves to the server's next-step message.
     */
    register: (
        email: string,
        password: string,
        name?: string,
        requestAdmin?: boolean,
    ) => Promise<string>;
    logout: () => Promise<void>;
    setUser: (u: User | null) => void;
    /** Start a real, isolated ephemeral no-account guest session (24h TTL). */
    startGuestPreview: () => Promise<User>;
    /** Leave guest mode (clears the guest session cookie before login/register). */
    exitGuest: () => Promise<void>;
    /** Ask to be promoted from curator to admin (an admin approves). */
    requestAdmin: () => Promise<void>;
    /** Role hierarchy check: curator < admin. */
    hasRole: (minimum: Role) => boolean;
}

const ROLE_RANK: Record<Role, number> = { curator: 1, admin: 2 };

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
    const [user, setUser] = useState<User | null>(null);
    const [initializing, setInitializing] = useState(true);

    // On boot, try to restore a session (registered or guest) from the httpOnly refresh cookie.
    useEffect(() => {
        let active = true;
        bootstrapSession()
            .then((u) => {
                if (active) setUser(u);
            })
            .finally(() => {
                if (active) setInitializing(false);
            });
        return () => {
            active = false;
        };
    }, []);

    const isGuest = Boolean(user?.is_anonymous);

    const value = useMemo<AuthContextValue>(
        () => ({
            user,
            initializing,
            isAuthenticated: !!user,
            isGuest,
            setUser,
            startGuestPreview: async () => {
                setGuestMode(false);
                const res = await startAnonymousSession();
                setUser(res.user);
                return res.user;
            },
            exitGuest: async () => {
                setGuestMode(false);
                if (user?.is_anonymous) {
                    try {
                        await apiLogout();
                    } catch {
                        /* ignore logout failure when exiting guest */
                    }
                }
                setUser(null);
            },
            hasRole: (minimum) => {
                if (!user) return false;
                if (minimum === 'admin' && user.is_anonymous) return false;
                return ROLE_RANK[user.role] >= ROLE_RANK[minimum];
            },
            login: async (email, password, remember) => {
                setGuestMode(false);
                const res = await apiLogin({ email, password, remember });
                setUser(res.user);
                return res.user;
            },
            register: async (email, password, name, requestAdmin) => {
                const res = await apiRegister({
                    email,
                    password,
                    name,
                    request_admin: requestAdmin,
                });
                return res.message;
            },
            requestAdmin: async () => {
                const updated = await apiRequestAdmin();
                setUser(updated);
            },
            logout: async () => {
                setGuestMode(false);
                await apiLogout();
                setUser(null);
            },
        }),
        [user, initializing, isGuest],
    );

    return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
    const ctx = useContext(AuthContext);
    if (!ctx) throw new Error('useAuth must be used within <AuthProvider>');
    return ctx;
}
