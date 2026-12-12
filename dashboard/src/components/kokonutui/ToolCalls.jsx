import { ChevronRight } from "lucide-react";
import { cn } from "../../lib/utils";
import { TextRewind } from "./TextRewind";
import { NotRecorded } from "./surface-card";

const STEPS = [
  { id: "vision", label: "Vision Saw", targetPanel: "hero" },
  { id: "planner", label: "Planner Proposed", targetPanel: "decision" },
  { id: "validator", label: "Validator Decided", targetPanel: "decision" },
  { id: "executor", label: "Command Sent", targetPanel: "printer" },
];

export function getHighlightedPanelForStep(activeStepIndex) {
  if (activeStepIndex === null || activeStepIndex < 0 || activeStepIndex >= STEPS.length) {
    return null;
  }
  return STEPS[activeStepIndex].targetPanel;
}

/**
 * Kokonut UI `AiToolCalls` pattern: compact agent execution walkthrough
 * stepping Vision -> Planner -> Validator -> Command Sent with `Next`.
 */
export function ToolCalls({
  layerData,
  activeStepIndex,
  onNextStep,
  onSelectStep,
}) {
  const vision = layerData?.vision;
  const plan = layerData?.plan;
  const sent = layerData?.command_sent;

  const getSummaryForStep = (stepId) => {
    if (stepId === "vision") {
      return vision?.defect_class ? (
        <span className="font-mono text-[11px] text-[#FAFAFA]">
          <TextRewind text={vision.defect_class} /> ({vision.region ?? "Not recorded"})
        </span>
      ) : (
        <NotRecorded />
      );
    }
    if (stepId === "planner") {
      if (!plan) return <NotRecorded label="No plan needed" />;
      return (
        <span className="font-mono text-[11px] text-[#FAFAFA]">
          <TextRewind text={plan.decision} />{" "}
          {plan.commands?.length ? `· ${plan.commands.join(", ")}` : ""}
        </span>
      );
    }
    if (stepId === "validator") {
      if (!plan) return <NotRecorded label="Skipped (no plan)" />;
      if (plan.allowed === true) {
        return <span className="font-mono text-[11px] text-[#FAFAFA]">allowed</span>;
      }
      if (plan.allowed === false) {
        return <span className="font-mono text-[11px] text-[#EF4444]">refused</span>;
      }
      return <NotRecorded />;
    }
    if (Array.isArray(sent) && sent.length > 0) {
      return (
        <span className="font-mono text-[11px] text-[#38BDF8]">
          {sent.join(", ")}
        </span>
      );
    }
    return <NotRecorded label="None sent" />;
  };

  return (
    <div className="flex h-full flex-col justify-between gap-2">
      <div className="space-y-1">
        {STEPS.map((step, index) => {
          const isCurrent = activeStepIndex === index;
          const isPast = activeStepIndex !== null && index < activeStepIndex;
          return (
            <button
              key={step.id}
              type="button"
              onClick={() => onSelectStep(isCurrent ? null : index)}
              className={cn(
                "flex w-full cursor-pointer items-center justify-between gap-2 rounded border px-2 py-1 text-left transition-colors",
                isCurrent
                  ? "border-[#38BDF8] bg-[#18181B]"
                  : isPast
                    ? "border-[#27272A] bg-[#09090B]/70"
                    : "border-[#27272A]/70 bg-[#09090B]/40 hover:border-[#3F3F46]"
              )}
            >
              <div className="flex items-center gap-2">
                <span
                  className={cn(
                    "font-mono text-[10px]",
                    isCurrent ? "text-[#38BDF8]" : "text-[#71717A]"
                  )}
                >
                  0{index + 1}
                </span>
                <span className="text-[12px] font-medium text-[#A1A1AA]">
                  {step.label}
                </span>
              </div>
              <div className="truncate">{getSummaryForStep(step.id)}</div>
            </button>
          );
        })}
      </div>

      <div className="flex items-center justify-between border-t border-[#27272A] pt-2">
        <span className="font-mono text-[10px] text-[#71717A] uppercase">
          {activeStepIndex === null
            ? "Click Next to trace loop"
            : `Step ${activeStepIndex + 1} / 4 · ${STEPS[activeStepIndex].targetPanel} panel`}
        </span>
        <button
          type="button"
          onClick={onNextStep}
          className="inline-flex cursor-pointer items-center gap-1 rounded border border-[#3F3F46] bg-[#18181B] px-2.5 py-1 font-mono text-[11px] font-medium text-[#FAFAFA] hover:border-[#38BDF8]"
        >
          <span>Next</span>
          <ChevronRight className="h-3 w-3 text-[#38BDF8]" />
        </button>
      </div>
    </div>
  );
}
