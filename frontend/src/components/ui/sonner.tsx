/**
 * EHS Studio 全局通知封装（基于 Sonner，自动同步日夜主题）
 */
import { Toaster as SonnerToaster, type ToasterProps } from 'sonner';
import { useTheme } from '@/design-system/theme';

export function Toaster(props: ToasterProps) {
  const { theme } = useTheme();
  return (
    <SonnerToaster
      theme={theme}
      richColors
      closeButton
      toastOptions={{
        classNames: {
          toast:
            'group border border-border bg-card text-card-foreground shadow-elevated rounded-lg text-[13px]',
          description: 'text-muted-foreground text-xs',
        },
      }}
      {...props}
    />
  );
}
