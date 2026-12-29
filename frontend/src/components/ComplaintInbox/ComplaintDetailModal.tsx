import { useEffect, useRef, useState } from "react";
import { extractErrorMessage, transitionComplaint } from "../../api/client";
import type { ComplaintRead, ComplaintStatus } from "../../types/complaint";
import { Badge, toneFromSeverity, toneFromStatus } from "../common/Badge";
import { InsightsPanel } from "../ComplaintForm/InsightsPanel";

interface ComplaintDetailModalProps {
  complaint: ComplaintRead;
  userRole: string;
  refreshing?: boolean;
  refreshError?: string;
  onClose: () => void;
  onUpdated: (updated: ComplaintRead) => void;
}

const FOCUSABLE_SELECTOR =
  'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

function formatTimestamp(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString();
}

function provenanceLabel(source: string | null | undefined): string {
  if (source === "server_extraction") return "Verified server-owned extraction";
  if (source === "legacy_client_snapshot") return "Legacy client snapshot (pre-Phase 2)";
  return "Manual entry (no AI extraction)";
}

export function ComplaintDetailModal({
  complaint,
  userRole,
  refreshing = false,
  refreshError = "",
  onClose,
  onUpdated,
}: ComplaintDetailModalProps) {
  const dialogRef = useRef<HTMLDivElement>(null);
  const closeButtonRef = useRef<HTMLButtonElement>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  const [targetStatus, setTargetStatus] = useState<ComplaintStatus | "">(
    complaint.allowed_transitions[0] ?? ""
  );
  const [investigationNotes, setInvestigationNotes] = useState(complaint.investigation_notes ?? "");
  const [resolutionSummary, setResolutionSummary] = useState(complaint.resolution_summary ?? "");
  const [transitionNote, setTransitionNote] = useState("");
  const [draftVersion, setDraftVersion] = useState(complaint.version);
  const [hasNewerServerVersion, setHasNewerServerVersion] = useState(false);
  const isDirtyRef = useRef(false);
  const prevComplaintIdRef = useRef(complaint.id);
  const [submitting, setSubmitting] = useState(false);
  const [actionError, setActionError] = useState("");
  const [actionSuccess, setActionSuccess] = useState("");

  useEffect(() => {
    if (prevComplaintIdRef.current !== complaint.id) {
      prevComplaintIdRef.current = complaint.id;
      isDirtyRef.current = false;
      setHasNewerServerVersion(false);
      setDraftVersion(complaint.version);
      setTargetStatus(complaint.allowed_transitions[0] ?? "");
      setInvestigationNotes(complaint.investigation_notes ?? "");
      setResolutionSummary(complaint.resolution_summary ?? "");
      setTransitionNote("");
      return;
    }
    if (complaint.version !== draftVersion) {
      if (isDirtyRef.current) {
        // Never overwrite unsaved admin edits; keep draftVersion so optimistic
        // concurrency (409) still protects against silent overwrites.
        setHasNewerServerVersion(true);
      } else {
        setDraftVersion(complaint.version);
        setHasNewerServerVersion(false);
        setTargetStatus(complaint.allowed_transitions[0] ?? "");
        setInvestigationNotes(complaint.investigation_notes ?? "");
        setResolutionSummary(complaint.resolution_summary ?? "");
      }
    }
  }, [
    complaint.id,
    complaint.version,
    complaint.allowed_transitions,
    complaint.investigation_notes,
    complaint.resolution_summary,
    draftVersion,
  ]);

  useEffect(() => {
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    closeButtonRef.current?.focus();

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onCloseRef.current();
        return;
      }
      if (event.key !== "Tab" || !dialogRef.current) return;
      const focusable = Array.from(
        dialogRef.current.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)
      ).filter((el) => el.offsetParent !== null);
      if (focusable.length === 0) {
        event.preventDefault();
        return;
      }
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };

    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.body.style.overflow = prevOverflow;
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, []);

  const canMutateLifecycle = userRole === "admin";
  const needsResolution = targetStatus === "Resolved" || targetStatus === "Closed";
  const needsReopenNote = complaint.status === "Closed" && targetStatus === "Under Investigation";

  const handleTransition = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!targetStatus) return;
    setSubmitting(true);
    setActionError("");
    setActionSuccess("");
    try {
      const updated = await transitionComplaint(complaint.id, {
        target_status: targetStatus,
        expected_version: draftVersion,
        note: transitionNote.trim() || null,
        investigation_notes: investigationNotes.trim() || null,
        resolution_summary: resolutionSummary.trim() || null,
      });
      isDirtyRef.current = false;
      setHasNewerServerVersion(false);
      setDraftVersion(updated.version);
      setTargetStatus(updated.allowed_transitions[0] ?? "");
      setInvestigationNotes(updated.investigation_notes ?? "");
      setResolutionSummary(updated.resolution_summary ?? "");
      setTransitionNote("");
      setActionSuccess(`Status updated to ${updated.status}.`);
      onUpdated(updated);
    } catch (err) {
      setActionError(extractErrorMessage(err));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      className="modal-backdrop"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div
        ref={dialogRef}
        className="modal-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby={`complaint-modal-title-${complaint.id}`}
      >
        <div className="modal-header">
          <div>
            <h2 id={`complaint-modal-title-${complaint.id}`}>Complaint #{complaint.id}</h2>
            <div className="modal-badges">
              <Badge label={complaint.status} tone={toneFromStatus(complaint.status)} />
              <Badge
                label={`Severity: ${complaint.severity || "Unassessed"}`}
                tone={toneFromSeverity(complaint.severity)}
              />
              <Badge label={`Priority: ${complaint.priority || "Unassigned"}`} tone="neutral" />
              {refreshing && <span className="modal-sync-note" role="status">Syncing latest…</span>}
            </div>
            {refreshError && (
              <p role="alert" className="modal-sync-error">
                Could not refresh latest record: {refreshError}
              </p>
            )}
          </div>
          <button
            ref={closeButtonRef}
            type="button"
            className="modal-close"
            onClick={onClose}
            aria-label="Close complaint details"
          >
            ×
          </button>
        </div>

        <div className="modal-body">
          <section className="modal-section">
            <h3>Description</h3>
            <p className="modal-description">{complaint.description || "No description provided."}</p>
          </section>

          <section className="modal-section">
            <h3>Product, Batch &amp; Intake Details</h3>
            <dl className="modal-dl">
              <dt>Product</dt>
              <dd>
                {complaint.product_name || "Not supplied"}
                {complaint.product_strength_grade ? ` (${complaint.product_strength_grade})` : ""}
              </dd>
              <dt>Batch / Lot</dt>
              <dd>{complaint.batch_lot_number || (complaint.batch_id ? `#${complaint.batch_id}` : "—")}</dd>
              <dt>Mfg / Expiry</dt>
              <dd>
                {complaint.manufacturing_date || "—"} / {complaint.expiry_date || "—"}
              </dd>
              <dt>Quantity</dt>
              <dd>{complaint.quantity_affected ?? "Not supplied"}</dd>
              <dt>Customer</dt>
              <dd>{complaint.customer_name || "Not supplied"}</dd>
              <dt>Source</dt>
              <dd>{complaint.complaint_source || "Not supplied"}</dd>
              <dt>Type</dt>
              <dd>{complaint.complaint_type || "Not supplied"}</dd>
              <dt>Complaint Date</dt>
              <dd>{complaint.complaint_date || "—"}</dd>
              <dt>Created</dt>
              <dd>{formatTimestamp(complaint.created_at)}</dd>
              <dt>Updated</dt>
              <dd>{formatTimestamp(complaint.updated_at)} (v{complaint.version})</dd>
            </dl>
          </section>

          <section className="modal-section">
            <h3>AI Provenance</h3>
            <dl className="modal-dl">
              <dt>Origin</dt>
              <dd>{provenanceLabel(complaint.provenance_source)}</dd>
              {complaint.extraction_id && (
                <>
                  <dt>Extraction ID</dt>
                  <dd className="modal-mono">{complaint.extraction_id}</dd>
                </>
              )}
              {complaint.ai_model_used && (
                <>
                  <dt>Model</dt>
                  <dd>{complaint.ai_model_used}</dd>
                </>
              )}
              {complaint.prompt_version && (
                <>
                  <dt>Prompt Version</dt>
                  <dd>{complaint.prompt_version}</dd>
                </>
              )}
              {complaint.ai_confidence !== null && complaint.ai_confidence !== undefined && (
                <>
                  <dt>Confidence</dt>
                  <dd>{Math.round(Number(complaint.ai_confidence) * 100)}%</dd>
                </>
              )}
            </dl>
          </section>

          <section className="modal-section">
            <h3>Lifecycle &amp; Resolution</h3>
            {(complaint.investigation_notes || complaint.resolution_summary) && (
              <dl className="modal-dl" style={{ marginBottom: "14px" }}>
                {complaint.investigation_notes && (
                  <>
                    <dt>Investigation</dt>
                    <dd>{complaint.investigation_notes}</dd>
                  </>
                )}
                {complaint.resolution_summary && (
                  <>
                    <dt>Resolution</dt>
                    <dd>{complaint.resolution_summary}</dd>
                  </>
                )}
                {complaint.resolved_at && (
                  <>
                    <dt>Resolved At</dt>
                    <dd>{formatTimestamp(complaint.resolved_at)}</dd>
                  </>
                )}
                {complaint.closed_at && (
                  <>
                    <dt>Closed At</dt>
                    <dd>{formatTimestamp(complaint.closed_at)}</dd>
                  </>
                )}
              </dl>
            )}

            {canMutateLifecycle ? (
              complaint.allowed_transitions.length > 0 ? (
                <form className="lifecycle-form" onSubmit={handleTransition}>
                  {hasNewerServerVersion && (
                    <p role="alert" className="modal-sync-error">
                      A newer version (v{complaint.version}) was loaded. Your unsaved draft was preserved; submit
                      to check for conflicts or close and reopen to load the latest values.
                    </p>
                  )}
                  <label>
                    Next Status
                    <select
                      value={targetStatus}
                      onChange={(e) => {
                        isDirtyRef.current = true;
                        setTargetStatus(e.target.value as ComplaintStatus);
                      }}
                      required
                    >
                      {complaint.allowed_transitions.map((status) => (
                        <option key={status} value={status}>
                          {status}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label>
                    Investigation Notes
                    <textarea
                      rows={2}
                      maxLength={8000}
                      value={investigationNotes}
                      onChange={(e) => {
                        isDirtyRef.current = true;
                        setInvestigationNotes(e.target.value);
                      }}
                      placeholder="Document root-cause findings or QA investigation steps…"
                    />
                  </label>
                  <label>
                    Resolution Summary{needsResolution ? " (required)" : ""}
                    <textarea
                      rows={2}
                      maxLength={8000}
                      required={needsResolution}
                      value={resolutionSummary}
                      onChange={(e) => {
                        isDirtyRef.current = true;
                        setResolutionSummary(e.target.value);
                      }}
                      placeholder="Summarize corrective action and justification before closing…"
                    />
                  </label>
                  <label>
                    Transition Note{needsReopenNote ? " (required to reopen)" : " (optional)"}
                    <input
                      type="text"
                      maxLength={4000}
                      required={needsReopenNote}
                      value={transitionNote}
                      onChange={(e) => {
                        isDirtyRef.current = true;
                        setTransitionNote(e.target.value);
                      }}
                      placeholder="Brief rationale recorded in the audit trail"
                    />
                  </label>
                  {actionError && (
                    <p role="alert" className="demo-error">
                      {actionError}
                    </p>
                  )}
                  {actionSuccess && (
                    <p role="status" className="modal-success">
                      {actionSuccess}
                    </p>
                  )}
                  <button type="submit" className="btn-primary-dark" disabled={submitting}>
                    {submitting ? "Updating…" : `Update to ${targetStatus}`}
                  </button>
                </form>
              ) : (
                <p className="modal-muted">No further status transitions are available.</p>
              )
            ) : (
              <p className="modal-muted">
                Read-only workflow view. Shared public demo accounts cannot change saved complaint lifecycle
                states; owner/admin sign-in is required to transition statuses.
              </p>
            )}
          </section>

          <section className="modal-section">
            <h3>Status History</h3>
            {complaint.status_history.length === 0 ? (
              <p className="modal-muted">
                No lifecycle transitions recorded yet. (Pre-Phase 3 records do not have fabricated history.)
              </p>
            ) : (
              <ol className="status-timeline">
                {complaint.status_history.map((event) => (
                  <li key={event.id}>
                    <div className="status-timeline-head">
                      <strong>
                        {event.previous_status} → {event.new_status}
                      </strong>
                      <small>{formatTimestamp(event.created_at)}</small>
                    </div>
                    <small className="modal-muted">
                      Actor: {event.actor_email || "unknown"} ({event.actor_role || "n/a"})
                    </small>
                    {event.note && <p>{event.note}</p>}
                  </li>
                ))}
              </ol>
            )}
          </section>

          <InsightsPanel complaintId={complaint.id} />
        </div>
      </div>
    </div>
  );
}
