import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render as renderRtl, type RenderResult } from '@testing-library/react';
import type { ReactNode } from 'react';

/** Sidebar tests render the project section, which now reads a shared Query cache. */
export function renderWithQuery(ui: ReactNode): RenderResult {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return renderRtl(<QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>);
}
