/** 设备级形象偏好，不随账号切换清除，也不与服务端同步。 */
import { create } from "zustand";
import { DEFAULT_MASCOT, MASCOTS, type MascotId } from "@/types/mascot";

const STORAGE_KEY = "cablab_mascot_v1";

function loadMascot(): MascotId {
  try {
    const saved = localStorage.getItem(STORAGE_KEY);
    return MASCOTS.find((mascot) => mascot.id === saved)?.id ?? DEFAULT_MASCOT;
  } catch {
    return DEFAULT_MASCOT;
  }
}

interface MascotState {
  selected: MascotId;
  setSelected: (id: MascotId) => boolean;
}

export const useMascotStore = create<MascotState>((set) => ({
  selected: loadMascot(),
  setSelected: (id) => {
    try {
      localStorage.setItem(STORAGE_KEY, id);
      set({ selected: id });
      return true;
    } catch {
      return false;
    }
  },
}));
