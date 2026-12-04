import React from "react";
import { ModelUsageTableProps } from "../types/index.js";
import { totalTokens, totalCost, formatUsd } from "./modelUsageLogic.js";

export const ModelUsageTable = ({
  usage,
  className,
  id,
  ariaLabel,
}: ModelUsageTableProps & { className?: string; id?: string; ariaLabel?: string }) => {
  return (
    <table>
      <thead>
        <tr>
          <th>Model</th>
          <th>Provider</th>
          <th>Complexity</th>
          <th>Tokens</th>
          <th>Cost</th>
        </tr>
      </thead>
      <tbody>
        {usage.map((u) => {
          return (
            <tr key={u.model}>
              <td>{u.model}</td>
              <td>{u.provider}</td>
              <td>{u.task_complexity}</td>
              <td>{u.tokens_used}</td>
              <td>{formatUsd(u.cost_usd)}</td>
            </tr>
          );
        })}
      </tbody>
      <tfoot>
        <tr>
          <td colSpan={5}>
            <strong>Totals:</strong> {totalTokens(usage)} tokens, {totalCost(usage)} cost
          </td>
        </tr>
      </tfoot>
    </table>
  );
};