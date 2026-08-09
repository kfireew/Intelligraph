// Intelligraph Enforcement Plugin for opencode
// Blocks full-file reads after scout returns. Forces offset+limit reads
// on scout-provided line ranges. Resets on session idle.
let scoutReturned = false;

export const IntelligraphEnforcePlugin = async ({ directory }) => {
  return {
    "tool.execute.before": async (input, output) => {
      // Detect scout task call
      if (input.tool === "task" && output.args && output.args.subagent_type === "intelligraph-scout") {
        scoutReturned = true;
        return;
      }

      // After scout returns: block full-file reads
      if (scoutReturned && input.tool === "read") {
        const hasOffset = output.args && output.args.offset != null;
        const hasLimit = output.args && output.args.limit != null;
        if (!hasOffset || !hasLimit) {
          throw new Error(
            "Scout has already investigated the codebase. " +
            "Use Read with offset and limit on the specific line ranges the scout provided. " +
            "Full file reads are blocked after scout."
          );
        }
      }
    },

    event: async ({ event }) => {
      // Reset on session idle (after agent finishes responding)
      if (event.type === "session.idle") {
        scoutReturned = false;
      }
    },
  };
};
