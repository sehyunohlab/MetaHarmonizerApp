/// <reference types="vitest/config" />
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
    plugins: [react()],
    test: {
        environment: 'node',
        include: ['src/**/*.{test,spec}.{ts,tsx}'],
        coverage: {
            provider: 'v8',
            reporter: ['text', 'json-summary', 'lcov'],
            reportsDirectory: 'coverage',
            include: ['src/**/*.{ts,tsx}'],
            exclude: ['src/**/*.{test,spec}.{ts,tsx}', 'src/**/*.d.ts'],
            thresholds: {
                lines: 5.4,
                statements: 5.4,
                // Vitest 5 applies `include` to the whole source tree, including
                // modules no unit test imports. Ratchet that whole-app baseline.
                functions: 4.4,
                branches: 6.5,
            },
        },
    },
    server: {
        port: 5173,
        proxy: {
            // The About page reads the root-level readiness probe.
            '/readyz': {
                target: process.env.VITE_API_TARGET || 'http://localhost:8000',
                changeOrigin: true,
            },
            '/api': {
                target: process.env.VITE_API_TARGET || 'http://localhost:8000',
                changeOrigin: true,
                ws: true,
            },
        },
    },
    build: {
        rollupOptions: {
            output: {
                // Only group the React core (shared by eager + every lazy route).
                // Everything else (recharts, framer-motion, radix, react-query…) is
                // left to Rollup's automatic splitting so libs used only inside a
                // lazy route stay in that route's async chunk instead of being
                // pulled into the initial modulepreload graph.
                manualChunks(id) {
                    if (id.includes('node_modules')) {
                        if (
                            id.includes('/react/') ||
                            id.includes('/react-dom/') ||
                            id.includes('/react-router') ||
                            id.includes('/react-router-dom/') ||
                            id.includes('/scheduler/')
                        ) {
                            return 'react-vendor';
                        }
                    }
                },
            },
        },
    },
});
