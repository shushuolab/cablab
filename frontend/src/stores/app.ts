/**
 * Global application state store (Zustand).
 *
 * Add slices or separate stores per domain as the app grows.
 */

import { create } from "zustand";

interface AppState {
  /** Whether the app is in a loading state (e.g. initial data fetch). */
  loading: boolean;
  setLoading: (loading: boolean) => void;
}

export const useAppStore = create<AppState>((set) => ({
  loading: false,
  setLoading: (loading) => set({ loading }),
}));
