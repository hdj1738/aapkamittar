import React, { useEffect, useState, useRef } from 'react';
import { ComponentProps } from '../../types';

export interface CountdownTimerProps extends ComponentProps {
  /**
   * Number of minutes to start the countdown from.
   */
  startMinutes: number;
  /**
   * Callback invoked every second with the remaining total seconds.
   */
  onTick: (remainingSeconds: number) => void;
  /**
   * Callback invoked once when the countdown reaches zero.
   */
  onFinish: () => void;
}

/**
 * CountdownTimer component.
 *
 * Renders a simple mm:ss countdown that starts from `startMinutes` and
 * automatically stops when it reaches 0. The component calls `onTick`
 * every second with the remaining seconds and `onFinish` once when the
 * timer ends.
 */
const CountdownTimer: React.FC<CountdownTimerProps> = ({
  startMinutes,
  onTick,
  onFinish,
  className,
  id,
  ariaLabel,
}) => {
  const [remainingSeconds, setRemainingSeconds] = useState(startMinutes * 60);
  const intervalRef = useRef<NodeJS.Timeout | null>(null);

  // Format seconds into mm:ss
  const formatTime = (seconds: number): string => {
    const mins = Math.floor(seconds / 60);
    const secs = seconds % 60;
    const pad = (n: number) => n.toString().padStart(2, '0');
    return `${pad(mins)}:${pad(secs)}`;
  };

  useEffect(() => {
    // Clear any existing interval when component mounts or startMinutes changes
    if (intervalRef.current) {
      clearInterval(intervalRef.current);
    }

    // Reset state when startMinutes changes
    setRemainingSeconds(startMinutes * 60);

    intervalRef.current = setInterval(() => {
      setRemainingSeconds((prev) => {
        const next = prev > 0 ? prev - 1 : 0;
        onTick(next);
        if (next === 0) {
          onFinish();
          if (intervalRef.current) {
            clearInterval(intervalRef.current);
            intervalRef.current = null;
          }
        }
        return next;
      });
    }, 1000);

    return () => {
      if (intervalRef.current) {
        clearInterval(intervalRef.current);
      }
    };
  }, [startMinutes, onTick, onFinish]);

  return (
    <div id={id} className={className} aria-label={ariaLabel}>
      {formatTime(remainingSeconds)}
    </div>
  );
};

export default CountdownTimer;
