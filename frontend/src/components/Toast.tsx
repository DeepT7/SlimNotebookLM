interface ToastProps {
  message: string;
  isError: boolean;
  visible: boolean;
}

export function Toast({ message, isError, visible }: ToastProps) {
  return (
    <div id="status" className={`${isError ? 'err ' : ''}${visible ? 'show' : ''}`} role="status" aria-live="polite">
      {message}
    </div>
  );
}
