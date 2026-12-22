import { useEffect } from 'react';

export function useDocumentTitle(title: string): void {
  useEffect(() => { document.title = `${title} | PulseAI AF spot-check (research prototype)`; }, [title]);
}
