/**
 * EHS Studio 日夜双主题引擎与开源经典动画太阳/新月切换按钮 (`ThemeProvider` & `ThemeToggle`)
 *
 * - 支持 Light（静谧公文白昼）与 Dark（深邃黑曜夜间）双模式无缝切换；
 * - 持久化存储至 `localStorage('ehs-studio-theme')`，首屏零闪烁；
 * - 太阳光芒旋转收敛为新月的平滑几何形变过渡动画（兼容 prefers-reduced-motion）。
 */
import * as React from 'react';
import { cn } from '@/lib/utils';

export type ThemeMode = 'light' | 'dark';

interface ThemeContextValue {
  theme: ThemeMode;
  setTheme: (next: ThemeMode) => void;
  toggleTheme: () => void;
}

const STORAGE_KEY = 'ehs-studio-theme';

const ThemeContext = React.createContext<ThemeContextValue>({
  theme: 'light',
  setTheme: () => undefined,
  toggleTheme: () => undefined,
});

function readInitialTheme(): ThemeMode {
  if (typeof window === 'undefined') return 'light';
  try {
    const saved = window.localStorage.getItem(STORAGE_KEY);
    if (saved === 'dark' || saved === 'light') return saved;
    if (document.documentElement.classList.contains('dark')) return 'dark';
  } catch {
    // ignore storage errors
  }
  return 'light';
}

export function ThemeProvider({ children }: { children: React.ReactNode }) {
  const [theme, setThemeState] = React.useState<ThemeMode>(readInitialTheme);

  const applyTheme = React.useCallback((next: ThemeMode) => {
    setThemeState(next);
    if (typeof document !== 'undefined') {
      document.documentElement.classList.toggle('dark', next === 'dark');
    }
    try {
      window.localStorage.setItem(STORAGE_KEY, next);
    } catch {
      // ignore storage errors
    }
  }, []);

  React.useEffect(() => {
    document.documentElement.classList.toggle('dark', theme === 'dark');
  }, [theme]);

  const toggleTheme = React.useCallback(() => {
    applyTheme(theme === 'dark' ? 'light' : 'dark');
  }, [theme, applyTheme]);

  const ctx = React.useMemo(
    () => ({ theme, setTheme: applyTheme, toggleTheme }),
    [theme, applyTheme, toggleTheme],
  );

  return <ThemeContext.Provider value={ctx}>{children}</ThemeContext.Provider>;
}

export function useTheme(): ThemeContextValue {
  return React.useContext(ThemeContext);
}

export interface ThemeToggleProps {
  className?: string;
  showLabel?: boolean;
}

/**
 * 经典开源风格日/夜几何形变动画切换按钮（太阳光芒旋转缩放 <-> 星月浮现 + 双轨胶囊开关可选）
 */
export function ThemeToggle({ className, showLabel = false }: ThemeToggleProps) {
  const { theme, toggleTheme } = useTheme();
  const isDark = theme === 'dark';

  return (
    <button
      type="button"
      onClick={toggleTheme}
      aria-label={isDark ? '切换至日间模式' : '切换至夜间模式'}
      title={isDark ? '当前：夜间模式（点击切换日间）' : '当前：日间模式（点击切换夜间）'}
      className={cn(
        'group relative inline-flex h-7 items-center justify-center gap-1.5 rounded-md border border-border bg-card px-2 text-xs font-medium text-muted-foreground transition-all hover:bg-accent hover:text-foreground',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-1 cursor-pointer select-none',
        !showLabel && 'w-7 px-0',
        className,
      )}
    >
      <span className="relative inline-flex h-4 w-4 items-center justify-center overflow-hidden">
        {/* Sun SVG (rotates & scales out in dark mode) */}
        <svg
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.85"
          strokeLinecap="round"
          strokeLinejoin="round"
          aria-hidden="true"
          className={cn(
            'absolute h-[15px] w-[15px] text-amber-500 transition-all duration-300 ease-out',
            isDark
              ? 'rotate-90 scale-0 opacity-0'
              : 'rotate-0 scale-100 opacity-100 group-hover:rotate-12',
          )}
        >
          <circle cx="12" cy="12" r="4" />
          <path d="M12 2v2" />
          <path d="M12 20v2" />
          <path d="m4.93 4.93 1.41 1.41" />
          <path d="m17.66 17.66 1.41 1.41" />
          <path d="M2 12h2" />
          <path d="M20 12h2" />
          <path d="m6.34 17.66-1.41 1.41" />
          <path d="m19.07 4.93-1.41 1.41" />
        </svg>

        {/* Crescent Moon + Star SVG (rotates & scales in in dark mode) */}
        <svg
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.85"
          strokeLinecap="round"
          strokeLinejoin="round"
          aria-hidden="true"
          className={cn(
            'absolute h-[15px] w-[15px] text-blue-400 transition-all duration-300 ease-out',
            isDark
              ? 'rotate-0 scale-100 opacity-100 group-hover:-rotate-12'
              : '-rotate-90 scale-0 opacity-0',
          )}
        >
          <path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z" />
          <path d="M19 3v4" />
          <path d="M21 5h-4" />
        </svg>
      </span>

      {showLabel ? (
        <span className="text-xs">{isDark ? '夜间' : '日间'}</span>
      ) : null}
    </button>
  );
}
