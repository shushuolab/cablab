import { create } from "zustand";

import type { PlanSummary } from "@/types/plan";
import * as planApi from "@/services/plan";

// ---------------------------------------------------------------------------
// Plan list store
// ---------------------------------------------------------------------------

interface PlanListState {
  plans: PlanSummary[];
  loading: boolean;
  error: string | null;

  fetchPlans: () => Promise<void>;
}

export const usePlanListStore = create<PlanListState>((set) => ({
  plans: [],
  loading: false,
  error: null,

  fetchPlans: async () => {
    set({ loading: true, error: null });
    try {
      const plans = await planApi.listPlans();
      set({ plans, loading: false });
    } catch (e) {
      set({ error: String(e), loading: false });
    }
  },
}));
