"use client";

import { useEffect, useRef } from "react";

export function useVisibilityPolling(callback: () => void | Promise<void>, intervalMs = 5000) {
  const cbRef = useRef(callback);
  cbRef.current = callback;

  useEffect(() => {
    const id = setInterval(() => {
      if (document.visibilityState !== "visible") return;
      const active = document.activeElement;
      if (active && (active.tagName === "INPUT" || active.tagName === "TEXTAREA")) return;
      void cbRef.current();
    }, intervalMs);
    return () => clearInterval(id);
  }, [intervalMs]);
}
