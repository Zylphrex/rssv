import { useCallback, useEffect, useRef, useState } from "react";

function resolveInitial<T>(initialValue: T | (() => T)): T {
  return initialValue instanceof Function ? initialValue() : initialValue;
}

export function useLocalStorageState<T>(
  key: string,
  initialValue: T | (() => T),
): [T, React.Dispatch<React.SetStateAction<T>>] {
  const [value, setValue] = useState<T>(() => {
    if (typeof window === "undefined") {
      return resolveInitial(initialValue);
    }
    try {
      const stored = window.localStorage.getItem(key);
      if (stored != null) return JSON.parse(stored) as T;
    } catch {
      // ignore malformed or inaccessible storage
    }
    return resolveInitial(initialValue);
  });

  const valueRef = useRef(value);

  useEffect(() => {
    valueRef.current = value;
  });

  const setState = useCallback<React.Dispatch<React.SetStateAction<T>>>(
    (update) => {
      const next =
        update instanceof Function ? update(valueRef.current) : update;
      valueRef.current = next;
      setValue(next);
      try {
        window.localStorage.setItem(key, JSON.stringify(next));
      } catch {
        // ignore quota or security errors
      }
    },
    [key],
  );

  useEffect(() => {
    if (typeof window === "undefined") return;
    const handleStorage = (e: StorageEvent) => {
      if (e.key !== key) return;
      let next: T;
      try {
        next =
          e.newValue == null
            ? resolveInitial(initialValue)
            : (JSON.parse(e.newValue) as T);
      } catch {
        next = resolveInitial(initialValue);
      }
      valueRef.current = next;
      setValue(next);
    };
    window.addEventListener("storage", handleStorage);
    return () => window.removeEventListener("storage", handleStorage);
  }, [key, initialValue]);

  return [value, setState];
}
