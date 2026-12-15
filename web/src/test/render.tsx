import { QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { createQueryClient } from "@/queryClient";
import { preloadPages, providerFuture, routerFuture, routes } from "@/routes";

// the pages are lazy chunks (revisione 15/12): loaded here, they render at once as before
await preloadPages();

export function renderApp(initialPath: string) {
  const queryClient = createQueryClient();
  const router = createMemoryRouter(routes, { initialEntries: [initialPath], future: routerFuture });
  const utils = render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} future={providerFuture} />
    </QueryClientProvider>,
  );
  return { ...utils, router, queryClient };
}
