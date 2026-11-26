import { useRef, useState, type DragEvent } from 'react';
import {
  AlertCircle,
  FileArchive,
  FileSpreadsheet,
  FileText,
  Image as ImageIcon,
  Loader2,
  Trash2,
  UploadCloud,
} from 'lucide-react';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import * as api from '@/lib/api';
import { cn } from '@/lib/utils';
import type { UploadDialogProps } from '@/types/props';

const ACCEPTED_EXTENSIONS = '.pdf,.docx,.doc,.xlsx,.xls,.csv,.zip,.png,.jpg,.jpeg,.webp';

function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function FileTypeIcon({ name }: { name: string }) {
  const lower = name.toLowerCase();
  if (lower.endsWith('.zip')) {
    return (
      <FileArchive
        className="w-4 h-4 shrink-0 text-amber-600 dark:text-amber-400"
        strokeWidth={1.75}
      />
    );
  }
  if (lower.endsWith('.xlsx') || lower.endsWith('.xls') || lower.endsWith('.csv')) {
    return (
      <FileSpreadsheet
        className="w-4 h-4 shrink-0 text-emerald-600 dark:text-emerald-400"
        strokeWidth={1.75}
      />
    );
  }
  if (
    lower.endsWith('.png') ||
    lower.endsWith('.jpg') ||
    lower.endsWith('.jpeg') ||
    lower.endsWith('.webp')
  ) {
    return (
      <ImageIcon
        className="w-4 h-4 shrink-0 text-violet-600 dark:text-violet-400"
        strokeWidth={1.75}
      />
    );
  }
  return (
    <FileText
      className="w-4 h-4 shrink-0 text-blue-600 dark:text-blue-400"
      strokeWidth={1.75}
    />
  );
}

export function UploadDialog({ open, onOpenChange, onUploaded }: UploadDialogProps) {
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [files, setFiles] = useState<File[]>([]);
  const [projectTitle, setProjectTitle] = useState('');
  const [projectId, setProjectId] = useState('');
  const [dragOver, setDragOver] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  function appendFiles(incoming: FileList | File[]) {
    setErrorMsg(null);
    const nextList = Array.from(incoming);
    if (nextList.length === 0) return;
    setFiles((prev) => {
      const seen = new Set(prev.map((f) => `${f.name}::${f.size}::${f.lastModified}`));
      const merged = [...prev];
      for (const f of nextList) {
        const key = `${f.name}::${f.size}::${f.lastModified}`;
        if (!seen.has(key)) {
          seen.add(key);
          merged.push(f);
        }
      }
      return merged;
    });
  }

  function removeFile(idx: number) {
    setFiles((prev) => prev.filter((_, i) => i !== idx));
  }

  function handleDrop(e: DragEvent<HTMLDivElement>) {
    e.preventDefault();
    e.stopPropagation();
    setDragOver(false);
    if (uploading) return;
    if (e.dataTransfer.files?.length) {
      appendFiles(e.dataTransfer.files);
    }
  }

  async function handleSubmit() {
    if (files.length === 0 || uploading) return;
    setUploading(true);
    setErrorMsg(null);
    try {
      const res = await api.uploadProjectFiles({
        files,
        projectTitle: projectTitle.trim() || undefined,
        projectId: projectId.trim() || undefined,
      });
      toast.success(`项目建档完成：${res.project_title}`, {
        description: `已自动嗅探 ${res.gate1.sniffed_files.length} 份企业收资文件，进入 01 收资裁决`,
      });
      await onUploaded(res);
      setFiles([]);
      setProjectTitle('');
      setProjectId('');
      onOpenChange(false);
    } catch (err) {
      const msg = err instanceof Error ? err.message : '上传或内容嗅探失败，请检查文件格式';
      setErrorMsg(msg);
      toast.error('收资包建档失败', { description: msg });
    } finally {
      setUploading(false);
    }
  }

  const totalBytes = files.reduce((acc, f) => acc + f.size, 0);

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!uploading) {
          setErrorMsg(null);
          onOpenChange(next);
        }
      }}
    >
      <DialogContent className="sm:max-w-[540px] bg-card text-card-foreground border-border">
        <DialogHeader>
          <DialogTitle className="text-[15px] font-semibold text-foreground">
            上传企业收资包 · 自动内容嗅探与建档
          </DialogTitle>
          <DialogDescription className="text-xs text-muted-foreground">
            支持任意命名的立项备案、可研报告、现状评价、原辅料/设备清单、类比检测、职业健康检查报告以及扫描图纸 / 总平面布置图 / 营业执照图片，系统将自动内容嗅探与多模态识图建账。
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-4 py-1">
          {/* Dropzone */}
          <div
            role="button"
            tabIndex={0}
            onClick={() => !uploading && inputRef.current?.click()}
            onKeyDown={(e) => {
              if ((e.key === 'Enter' || e.key === ' ') && !uploading) {
                e.preventDefault();
                inputRef.current?.click();
              }
            }}
            onDragOver={(e) => {
              e.preventDefault();
              if (!uploading) setDragOver(true);
            }}
            onDragLeave={(e) => {
              e.preventDefault();
              setDragOver(false);
            }}
            onDrop={handleDrop}
            className={cn(
              'rounded-lg border border-dashed px-5 py-6 text-center transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-1',
              dragOver
                ? 'border-blue-500 bg-blue-50/50 dark:bg-blue-950/35'
                : 'border-border bg-muted/40 hover:border-muted-foreground/50 hover:bg-muted/70',
              uploading && 'opacity-60 pointer-events-none',
            )}
          >
            <input
              ref={inputRef}
              type="file"
              multiple
              accept={ACCEPTED_EXTENSIONS}
              className="hidden"
              onChange={(e) => {
                if (e.target.files) appendFiles(e.target.files);
                e.target.value = '';
              }}
            />
            <UploadCloud
              className="w-7 h-7 mx-auto text-muted-foreground mb-2"
              strokeWidth={1.6}
            />
            <p className="text-xs font-medium text-foreground">
              拖拽文件至此，或点击选择本地收资文件
            </p>
            <p className="text-[11px] text-muted-foreground mt-1">
              支持格式：PDF / DOCX / DOC / XLSX / XLS / CSV / ZIP / PNG / JPG / WEBP（支持扫描图纸 / 总平面布置图 / 营业执照图片多模态识图）
            </p>
          </div>

          {/* Optional Project Metadata */}
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div className="space-y-1">
              <label
                htmlFor="upload-project-title"
                className="text-xs font-medium text-foreground"
              >
                项目名称 <span className="text-muted-foreground font-normal">（选填）</span>
              </label>
              <Input
                id="upload-project-title"
                value={projectTitle}
                onChange={(e) => setProjectTitle(e.target.value)}
                placeholder="留空则从备案证/可研自动提取"
                disabled={uploading}
                className="h-8 text-xs"
              />
            </div>
            <div className="space-y-1">
              <label
                htmlFor="upload-project-id"
                className="text-xs font-medium text-foreground"
              >
                项目代号 <span className="text-muted-foreground font-normal">（选填）</span>
              </label>
              <Input
                id="upload-project-id"
                value={projectId}
                onChange={(e) => setProjectId(e.target.value)}
                placeholder="如 changxing_resin_v2"
                disabled={uploading}
                className="h-8 text-xs font-mono"
              />
            </div>
          </div>

          {/* Selected Files List (native bounded scroll container) */}
          {files.length > 0 && (
            <div className="space-y-1.5">
              <div className="flex items-center justify-between text-xs text-muted-foreground tabular-nums">
                <span>已选文件（{files.length} 份）</span>
                <span>合计 {formatFileSize(totalBytes)}</span>
              </div>
              <div className="max-h-44 overflow-y-auto overscroll-contain rounded-md border border-border bg-card">
                <ul className="divide-y divide-border/60">
                  {files.map((file, idx) => (
                    <li
                      key={`${file.name}-${file.size}-${file.lastModified}`}
                      className="flex items-center gap-2.5 px-3 py-2 text-xs"
                    >
                      <FileTypeIcon name={file.name} />
                      <span className="truncate flex-1 text-foreground">{file.name}</span>
                      <span className="font-mono text-[11px] text-muted-foreground tabular-nums shrink-0">
                        {formatFileSize(file.size)}
                      </span>
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon-sm"
                        disabled={uploading}
                        onClick={() => removeFile(idx)}
                        aria-label={`移除 ${file.name}`}
                        className="text-muted-foreground hover:text-rose-600 dark:hover:text-rose-400 shrink-0"
                      >
                        <Trash2 className="w-3.5 h-3.5" strokeWidth={1.75} />
                      </Button>
                    </li>
                  ))}
                </ul>
              </div>
            </div>
          )}

          {errorMsg && (
            <div className="flex items-start gap-2 rounded-md border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/35 px-3 py-2 text-xs text-rose-700 dark:text-rose-300">
              <AlertCircle className="w-4 h-4 shrink-0 mt-0.5" strokeWidth={1.75} />
              <span className="leading-relaxed">{errorMsg}</span>
            </div>
          )}
        </div>

        <DialogFooter className="gap-2 sm:gap-2">
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={uploading}
            onClick={() => onOpenChange(false)}
          >
            取消
          </Button>
          <Button
            type="button"
            size="sm"
            disabled={files.length === 0 || uploading}
            onClick={() => void handleSubmit()}
            className="gap-1.5"
          >
            {uploading && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
            <span>{uploading ? '正在嗅探与解析收资包...' : '开始内容嗅探与建档'}</span>
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
