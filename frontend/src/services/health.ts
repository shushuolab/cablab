/**
 * Health-check API service.
 */

import api from "./api";

export interface HealthResponse {
  status: string;
  version: string;
}

export async function fetchHealth(): Promise<HealthResponse> {
  return api.get("health").json<HealthResponse>();
}
