// Intelligraph Enforcement Plugin B (plan-gate) for opencode
// After scout returns: blocks the FIRST read attempt, telling the model
// to write its plan first. After that, all reads are allowed (full and
// offset+limit). Resets on session idle.
let scoutReturned = false;
let planGateLifted = false;

export const IntelligraphEnforcePlugin = async ({ directory }) => {
  return {
    "tool.execute.before": async (input, output) => {
      // Detect scout task call
      if (input.tool === "task" && output.args && output.args.subagent_type === "intelligraph-scout") {
        scoutReturned = true;
        planGateLifted = false;
        return;
      }

      // After scout: block first read, then lift gate
      if (scoutReturned && !planGateLifted && input.tool === "read") {
        planGateLifted = true;
        throw new Error(
          "Scout has already investigated the codebase. " +
          "Write your plan NOW using the scout's findings. " +
          "After planning, you can read the files you need to edit."
        );
      }
    },

    event: async ({ event }) => {
      // Reset on session idle
      if (event.type === "session.idle") {
        scoutReturned = false;
        planGateLifted = false;
      }
    },
  };
};
