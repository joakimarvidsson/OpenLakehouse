import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from "react";
import { readLocal, writeLocal } from "./storage";

const KEY = "olh.project";

interface ProjectCtx {
  projectId: string | null;
  setProjectId: (id: string | null) => void;
}

const Ctx = createContext<ProjectCtx>({ projectId: null, setProjectId: () => {} });

export function ProjectProvider({ children }: { children: ReactNode }) {
  const [projectId, setState] = useState<string | null>(() => readLocal(KEY));
  const setProjectId = useCallback((id: string | null) => {
    writeLocal(KEY, id);
    setState(id);
  }, []);
  const value = useMemo(() => ({ projectId, setProjectId }), [projectId, setProjectId]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export const useProject = () => useContext(Ctx);
