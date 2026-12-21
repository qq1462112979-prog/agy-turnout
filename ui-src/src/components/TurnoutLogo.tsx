export interface TurnoutLogoProps {
  size?: number;
  status?: 'running' | 'ready' | 'warning';
  statusLabel?: string;
  className?: string;
}

/**
 * Turnout brand mark: flat borderless split-prism geometry
 * (equilateral prism split by a parallel negative-space turnout cut).
 */
export function TurnoutLogo({
  size = 20,
  status,
  statusLabel,
  className,
}: TurnoutLogoProps) {
  return (
    <span
      className={`relative inline-flex items-center justify-center shrink-0 text-ink-primary${
        className ? ` ${className}` : ''
      }`}
      title={statusLabel}
      aria-label={statusLabel || 'Turnout'}
    >
      <svg width={size} height={size} viewBox="0 0 128 128" fill="none" aria-hidden="true">
        <path fill="currentColor" d="M64 18L14 108H54L84 54Z" />
        <path fill="currentColor" d="M92 68.4L70 108H114Z" />
      </svg>
      {status ? (
        <span
          className={`absolute -right-0.5 -bottom-0.5 w-2 h-2 rounded-full ring-[1.5px] ring-surface-0 ${
            status === 'running'
              ? 'bg-status-info animate-pulse'
              : status === 'ready'
                ? 'bg-status-success'
                : 'bg-status-warning'
          }`}
        />
      ) : null}
    </span>
  );
}
