import React from "react";
import { TaskListProps } from "../types/index.js";
import { formatTaskStatus, nextStatuses } from "./taskListLogic.js";

export const TaskList = ({
  tasks,
  onTaskStatusChange,
  className,
  id,
  ariaLabel,
}: TaskListProps & { className?: string; id?: string; ariaLabel?: string }) => {
  return (
    <ul className={className} id={id} aria-label={ariaLabel}>
      {tasks.map((task) => {
        return (
          <li key={task.task_id}>
            <span>
              {task.task_id}: {task.assigned_agent} - {formatTaskStatus(task.completion_status)}
            </span>
            <div>
              {nextStatuses(task.completion_status).map((next) => (
                <button key={next} onClick={() => onTaskStatusChange(task.task_id, next)}>
                  {next}
                </button>
              ))}
            </div>
          </li>
        );
      })}
    </ul>
  );
};