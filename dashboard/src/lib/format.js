const timeFormatter = new Intl.DateTimeFormat(undefined, {
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});

const dateTimeFormatter = new Intl.DateTimeFormat(undefined, {
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});

const decimalFormatter1 = new Intl.NumberFormat(undefined, {
  minimumFractionDigits: 1,
  maximumFractionDigits: 1,
});

const decimalFormatter3 = new Intl.NumberFormat(undefined, {
  minimumFractionDigits: 3,
  maximumFractionDigits: 3,
});

export function formatTimestamp(isoString) {
  if (!isoString) return "Not recorded";
  const parsed = new Date(isoString);
  if (Number.isNaN(parsed.getTime())) return String(isoString);
  return dateTimeFormatter.format(parsed);
}

export function formatTimeOnly(isoString) {
  if (!isoString) return "--:--:--";
  const parsed = new Date(isoString);
  if (Number.isNaN(parsed.getTime())) return String(isoString);
  return timeFormatter.format(parsed);
}

export function formatFixed1(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) {
    return null;
  }
  return decimalFormatter1.format(Number(val));
}

export function formatFixed3(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) {
    return null;
  }
  return decimalFormatter3.format(Number(val));
}

export function formatRecommendation(decision, plan, verifier, execution = null) {
  if (verifier?.verdict && verifier.verdict !== "better") {
    return `ROLLBACK & HUMAN REVIEW (${verifier.verdict})`;
  }
  const next = decision?.next ?? plan?.decision ?? null;
  if (next === "resume") return "CONTINUE PRINT";
  if (next === "executor") {
    if (execution?.sent?.length > 0) return "BOUNDED FIX APPLIED";
    if (execution?.withheld) return "BOUNDED FIX WITHHELD (DRYRUN)";
    return "APPLY BOUNDED FIX";
  }
  if (next === "plan") return "APPLY BOUNDED FIX";
  if (next === "planner") return "GENERATE CORRECTION PLAN";
  if (next === "verifier") return "AWAIT VERIFICATION";
  if (next === "wait") return "OBSERVE NEXT CHECKPOINT";
  if (
    next === "human" ||
    next === "escalate" ||
    next === "escalate_human" ||
    next === "human_flag"
  ) {
    return "ESCALATE TO HUMAN";
  }
  if (next === "cancel" || next === "stop") return "HALT & CANCEL PRINT";
  if (next) return String(next).replace(/_/g, " ").toUpperCase();
  return "NOT RECORDED";
}

export function recommendationTone(decision, plan, verifier) {
  if (verifier?.verdict && verifier.verdict !== "better") {
    return "escalate";
  }
  const next = decision?.next ?? plan?.decision ?? null;
  if (
    next === "human" ||
    next === "escalate" ||
    next === "escalate_human" ||
    next === "human_flag" ||
    next === "cancel" ||
    next === "stop"
  ) {
    return "escalate";
  }
  if (next === "executor" || next === "plan" || next === "planner" || next === "wait") {
    return "action";
  }
  if (next === "resume") {
    return "ok";
  }
  return "muted";
}

export function classifyVisionStatus(vision, gate) {
  if (!vision) {
    return {
      kind: "missing",
      label: "Not recorded",
      badgeText: "No vision result",
      verdictTag: "NOT RECORDED",
      isPass: false,
      isFail: false,
    };
  }
  if (vision.parse_ok === false) {
    return {
      kind: "parse_failed",
      label: "Parse failed (unassessable)",
      badgeText: "PARSE FAILED",
      verdictTag: gate?.route ? String(gate.route).toUpperCase() : "PARSE FAILED",
      isPass: false,
      isFail: true,
    };
  }
  if (vision.assessable === false) {
    return {
      kind: "unassessable",
      label: "Unassessable surface",
      badgeText: "UNASSESSABLE",
      verdictTag: gate?.route ? String(gate.route).toUpperCase() : "UNASSESSABLE",
      isPass: false,
      isFail: true,
    };
  }
  if (vision.defect_class && vision.defect_class !== "clean") {
    const desc = `${vision.defect_class} (${vision.severity ?? "unknown"})`;
    return {
      kind: "defect",
      label: desc,
      badgeText: desc,
      verdictTag: gate?.route ? String(gate.route).toUpperCase() : "FLAGGED",
      isPass: false,
      isFail: true,
    };
  }
  if (vision.parse_ok === true && vision.defect_class === "clean") {
    return {
      kind: "clean",
      label: "0 detected (PASS)",
      badgeText: "PASS · clean",
      verdictTag: "PASSED",
      isPass: true,
      isFail: false,
    };
  }
  return {
    kind: "unknown",
    label: "Not recorded",
    badgeText: "UNKNOWN",
    verdictTag: gate?.route ? String(gate.route).toUpperCase() : "UNKNOWN",
    isPass: false,
    isFail: false,
  };
}
