import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from "react";
import { readLocal, writeLocal } from "./storage";

// Catalog environment (ADR-0034): which Polaris catalog the Data Explorer, SQL editor and
// search work against. "prod" is the main catalog; dev/test are separate catalogs.
const KEY = "olh.environment";
export const PROD = "prod";

interface EnvironmentCtx {
  env: string;
  setEnv: (env: string) => void;
}

const Ctx = createContext<EnvironmentCtx>({ env: PROD, setEnv: () => {} });

export function EnvironmentProvider({ children }: { children: ReactNode }) {
  const [env, setState] = useState<string>(() => readLocal(KEY) || PROD);
  const setEnv = useCallback((next: string) => {
    writeLocal(KEY, next === PROD ? null : next);
    setState(next || PROD);
  }, []);
  const value = useMemo(() => ({ env, setEnv }), [env, setEnv]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export const useCatalogEnv = () => useContext(Ctx);

/** Query value for the API: omitted for prod so URLs stay as before. */
export const envQuery = (env: string | undefined) => (env && env !== PROD ? env : undefined);
