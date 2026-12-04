export function nextStatuses(current: "pending" | "in_progress" | "completed" | "blocked"): ("in_progress" | "completed" | "blocked")[] {
  switch (current) {
    case "pending":
      return ["in_progress", "blocked"];
    case "in_progress":
      return ["completed", "blocked"];
    case "blocked":
      return ["in_progress"];
    case "completed":
      return [];
  }
}

export function formatTaskStatus(status: "pending" | "in_progress" | "completed" | "blocked"): string {
  switch (status) {
    case "pending":
      return "Pending";
    case "in_progress":
      return "In progress";
    case "completed":
      return "Completed";
    case "blocked":
      return "Blocked";
  }
}