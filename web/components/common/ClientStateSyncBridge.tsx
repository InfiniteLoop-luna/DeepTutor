"use client";

import { useEffect } from "react";

import { fetchAuthStatus } from "@/lib/auth";
import { RECOVERY_PRINCIPAL_CHANGED, recoveryPrincipal } from "@/lib/recovery-principal";
import { prepareClientStateCache, startClientStateSync } from "@/context/client-state-sync";

/**
 * Keeps local client preferences, workspace layout, and UI choices synchronized
 * with the DeepTutor server across browsers and desktop clients.
 */
export default function ClientStateSyncBridge() {
  useEffect(() => {
    let active = true;
    let principal: string | null | undefined;
    let stopSync: (() => void) | undefined;
    const onPrincipalChanged = () => {
      const next = recoveryPrincipal();
      if (!active || next === principal) return;
      stopSync?.();
      prepareClientStateCache(next);
      principal = next;
      stopSync = next === null ? undefined : startClientStateSync(next);
    };
    window.addEventListener(RECOVERY_PRINCIPAL_CHANGED, onPrincipalChanged);
    if (recoveryPrincipal() !== null) onPrincipalChanged();
    else void fetchAuthStatus().then((status) => {
      if (status !== null) onPrincipalChanged();
    });
    return () => {
      active = false;
      window.removeEventListener(
        RECOVERY_PRINCIPAL_CHANGED,
        onPrincipalChanged,
      );
      stopSync?.();
    };
  }, []);

  return null;
}
