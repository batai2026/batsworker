import { create } from "zustand";
import type { SurfaceVisibility } from "../api";

// UI 偏好（视图状态）：rail/sidebar 可见性、审批模式、上下文条、滚动跟随、命令面板搜索。
// 与 sessionStore / activeSessionStore / runStore 同批迁移（见 docs/design/gui-state-zustand.md）：
// App.tsx 曾以五个 useState 声明它们，每次消费方要读/写都必须把这些值从 App.tsx 往下传。
// 这五个值的共同点是「跨组件、且带后端持久化语义」—— contextBar / surfaces 由 loadSettings
// 从后端恢复，mode 由 useSessionConnect / useGateResponders 在会话事件里改写。

// React 的 Dispatch<SetStateAction<T>> 形状：允许 updater 函数，现有 hook 的依赖
// 类型（useSessionConnect / useGateResponders / SessionActionsDeps 等）无需改动。
type Setter<T> = (next: T | ((prev: T) => T)) => void;

type UiPrefsStore = {
  surfaces: SurfaceVisibility;
  mode: string;
  contextBar: boolean;
  following: boolean;
  searchOpen: boolean;
  setSurfaces: Setter<SurfaceVisibility>;
  setMode: Setter<string>;
  setContextBar: Setter<boolean>;
  setFollowing: Setter<boolean>;
  setSearchOpen: Setter<boolean>;
};

export const useUiPrefsStore = create<UiPrefsStore>((set) => ({
  surfaces: { cowork: true, chat: false, code: false },
  mode: "interactive",
  contextBar: false,
  following: true,
  searchOpen: false,
  setSurfaces: (next) =>
    set((s) => ({ surfaces: typeof next === "function" ? next(s.surfaces) : next })),
  setMode: (next) =>
    set((s) => ({ mode: typeof next === "function" ? next(s.mode) : next })),
  setContextBar: (next) =>
    set((s) => ({ contextBar: typeof next === "function" ? next(s.contextBar) : next })),
  setFollowing: (next) =>
    set((s) => ({ following: typeof next === "function" ? next(s.following) : next })),
  setSearchOpen: (next) =>
    set((s) => ({ searchOpen: typeof next === "function" ? next(s.searchOpen) : next })),
}));
