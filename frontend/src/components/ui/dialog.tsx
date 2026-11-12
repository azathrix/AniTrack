import * as DialogPrimitive from "@radix-ui/react-dialog";
import { X } from "lucide-react";
import type { ReactNode } from "react";
export function Dialog({
  title,
  description,
  open,
  onClose,
  children,
  wide = false,
  panel = false,
  footer,
  bodyClassName = "",
}: {
  title: string;
  description?: string;
  open: boolean;
  onClose: () => void;
  children: ReactNode;
  wide?: boolean;
  panel?: boolean;
  footer?: ReactNode;
  bodyClassName?: string;
}) {
  return (
    <DialogPrimitive.Root
      open={open}
      onOpenChange={(v) => {
        if (!v) onClose();
      }}
    >
      <DialogPrimitive.Portal>
        <DialogPrimitive.Overlay className="dialog-overlay" />
        <DialogPrimitive.Content
          className={`dialog ${wide ? "dialog-wide" : ""} ${panel ? "dialog-panel" : ""}`}
          aria-describedby={description ? "dialog-description" : undefined}
          onEscapeKeyDown={(event) => {
            if (document.activeElement?.closest('[role="menu"], [data-escape-edit]')) event.preventDefault();
          }}
        >
          <header>
            <div>
              <DialogPrimitive.Title>{title}</DialogPrimitive.Title>
              {description && (
                <DialogPrimitive.Description id="dialog-description">
                  {description}
                </DialogPrimitive.Description>
              )}
            </div>
            <DialogPrimitive.Close
              className="btn btn-ghost btn-icon"
              aria-label="关闭"
            >
              <X size={20} />
            </DialogPrimitive.Close>
          </header>
          {panel ? <div className={`dialog-body ${bodyClassName}`}>{children}</div> : children}
          {footer}
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  );
}
