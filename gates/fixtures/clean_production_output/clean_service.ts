export interface TaskInput {
  id: string;
  title: string;
}

export async function formatTaskTitle(input: TaskInput): Promise<string> {
  const normalized = input.title.trim();
  if (!normalized) {
    throw new Error("Task title cannot be empty.");
  }
  return `[${input.id}] ${normalized}`;
}

export async function runTaskPipeline(input: TaskInput): Promise<string> {
  return await formatTaskTitle(input);
}
