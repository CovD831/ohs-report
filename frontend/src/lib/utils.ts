import { type ClassValue, clsx } from 'clsx';
import { twMerge } from 'tailwind-merge';

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

export function cleanCategoryLabel(raw: string | undefined | null): string {
  if (!raw) return '工程资料';
  return raw
    .replace(/^C\d+[_\-\s]*/, (m) => `${m.slice(0, 3)} `)
    .replace(/_/g, ' ')
    .trim();
}

export function cleanDisplayText(raw: string | undefined | null): string {
  if (!raw) return '—';
  return raw.replace(/_/g, ' ').replace(/\s+/g, ' ').trim();
}
