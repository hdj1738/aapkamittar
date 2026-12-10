import React, { useState, ChangeEvent, FormEvent } from 'react';
import { TaskListProps, Task } from '../types/index';

export const TodoList: React.FC<TaskListProps> = ({ tasks, onTaskStatusChange }) => {
  const [taskList, setTaskList] = useState<Task[]>(tasks);
  const [newTaskTitle, setNewTaskTitle] = useState<string>('');

  const handleInputChange = (e: ChangeEvent<HTMLInputElement>) => {
    setNewTaskTitle(e.target.value);
  };

  const handleAddTask = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    if (!newTaskTitle.trim()) return;
    const newTask: Task = {
      task_id: Date.now().toString(),
      title: newTaskTitle.trim(),
      completion_status: false,
    };
    const updatedTasks = [...taskList, newTask];
    setTaskList(updatedTasks);
    setNewTaskTitle('');
    // Notify parent of status change for the new task
    onTaskStatusChange(newTask.task_id, newTask.completion_status);
  };

  const toggleTask = (id: string) => {
    const updated = taskList.map(t =>
      t.task_id === id ? { ...t, completion_status: !t.completion_status } : t
    );
    setTaskList(updated);
    const changedTask = updated.find(t => t.task_id === id);
    if (changedTask) {
      onTaskStatusChange(changedTask.task_id, changedTask.completion_status);
    }
  };

  return (
    <div>
      <ul>
        {taskList.map(task => (
          <li key={task.task_id}>
            <label>
              <input
                type="checkbox"
                checked={task.completion_status}
                onChange={() => toggleTask(task.task_id)}
              />
              {task.title}
            </label>
          </li>
        ))}
      </ul>
      <form onSubmit={handleAddTask}>
        <input
          type="text"
          value={newTaskTitle}
          onChange={handleInputChange}
          placeholder="New task"
          aria-label="New task"
        />
        <button type="submit">Add Task</button>
      </form>
    </div>
  );
};