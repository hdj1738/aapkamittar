import React, { useState } from "react";
import { ComponentProps } from "../types/index.js";

export const Counter = ({ className, id, ariaLabel }: ComponentProps) => {
  const [count, setCount] = useState(0);
  return (
    <div className={className} id={id} aria-label={ariaLabel}>
      <p>Count: {count}</p>
      <button onClick={() => setCount(count + 1)}>Increment</button>
    </div>
  );
};