import { readQuestion } from "./questions";
import rows from "./examples.json";

// Saved attempts reference these IDs across upgrades and devices.
export const examples = rows.map(row => readQuestion(row, row.id));
