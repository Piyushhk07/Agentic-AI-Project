# Checkpoint Target & Label Design

> **Phase:** 1.4.4 (Design Only)

---

## 1. Eligibility & "Still In Progress at $T$" Rule

A checkpoint at timestamp $T$ is **eligible** for supervised training/evaluation **only if**:
1. The execution's terminal status is in `{'succeeded', 'failed', 'timeout'}` (`cancelled`, `pending`, and `running` remain **excluded**, never mapped to 0 or 1).
2. The execution has **not yet completed** at $T$:
   $$\text{execution.completed\_at} > T$$
   Specifically, if the execution already failed or timed out at or before $T$ ($\text{completed\_at} \le T$), or if $T$ is the final step's completion timestamp ($T = \text{completed\_at}$), that checkpoint is **excluded** because the outcome is already known at $T$ (zero remaining horizon!).
3. **Minimum Remaining Execution Horizon:**
   $$\text{remaining\_horizon\_ms} = (\text{execution.completed\_at} - T) \times 1000 \ge H_{\min}$$
   Recommended $H_{\min} = \mathbf{100\text{ ms}}$ (or $\ge 1$ remaining step after checkpoint $k$, i.e., `k < actual_total_steps`), ensuring the prediction is genuinely ahead of failure rather than at the exact instant of termination.

---

## 2. Binary Target Definition

- **`target_will_fail = 1`**: Execution is still in progress at $T$ ($\text{completed\_at} > T + H_{\min}$) and eventually terminates with `status IN ('failed', 'timeout')`.
- **`target_will_fail = 0`**: Execution is still in progress at $T$ ($\text{completed\_at} > T + H_{\min}$) and eventually terminates with `status == 'succeeded'`.

---

## 3. Handling Failed vs. Timeout & Pre-Checkpoint Failures

- **Already failed before $T$:** Excluded from checkpoint dataset (`excluded_reason: "already_terminated_at_or_before_T"`).
- **Transient step failure before $T$ (e.g., `recovery_after_transient_failure`):** The execution is *still running* at $T$ ($\text{completed\_at} > T$). Its prior step error is a valid input feature (`error_events_so_far`, `tool_failure_count_so_far`), and its target remains the eventual outcome (`0` if recovery succeeds, `1` if recovery fails).
- **Failed vs. Timeout tracking:** Both map to `target_will_fail = 1`, while `status` (`failed` vs `timeout`) is retained in metadata for separate evaluation breakdowns.
- **Lead Time Metadata (Evaluation Only, Never a Feature):**
  $$\text{lead\_time\_ms} = (\text{execution.completed\_at} - T) \times 1000$$

