import { useCallback, useEffect, useRef, useState } from "react";
import { extractErrorMessage, getComplaint, getComplaintSummary, listComplaints } from "../api/client";
import { Badge, toneFromSeverity, toneFromStatus } from "../components/common/Badge";
import { ComplaintDetailModal } from "../components/ComplaintInbox/ComplaintDetailModal";
import type {
  ComplaintRead,
  ComplaintSort,
  ComplaintStatus,
  ComplaintSummary,
  Priority,
  Severity,
} from "../types/complaint";

const PAGE_SIZE = 10;

interface ComplaintInboxProps {
  userRole: string;
}

export function ComplaintInbox({ userRole }: ComplaintInboxProps) {
  const [items, setItems] = useState<ComplaintRead[]>([]);
  const [total, setTotal] = useState(0);
  const [summary, setSummary] = useState<ComplaintSummary | null>(null);
  const [selected, setSelected] = useState<ComplaintRead | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const [searchInput, setSearchInput] = useState("");
  const [debouncedQuery, setDebouncedQuery] = useState("");
  const [severity, setSeverity] = useState<Severity | "">("");
  const [priority, setPriority] = useState<Priority | "">("");
  const [status, setStatus] = useState<ComplaintStatus | "">("");
  const [sort, setSort] = useState<ComplaintSort>("newest");
  const [page, setPage] = useState(1);

  const lastTriggerRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedQuery(searchInput.trim());
      setPage(1);
    }, 300);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  const loadSummary = useCallback(async () => {
    try {
      setSummary(await getComplaintSummary());
    } catch {
      // Non-fatal: list view still reports errors explicitly.
    }
  }, []);

  const refresh = useCallback(async () => {
    setBusy(true);
    setError("");
    try {
      const result = await listComplaints({
        page,
        page_size: PAGE_SIZE,
        q: debouncedQuery,
        severity,
        priority,
        status,
        sort,
      });
      setItems(result.items);
      setTotal(result.total);
    } catch (err) {
      setError(extractErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }, [page, debouncedQuery, severity, priority, status, sort]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    void loadSummary();
  }, [loadSummary]);

  const hasFilters = Boolean(debouncedQuery || severity || priority || status || sort !== "newest");
  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const rangeStart = total === 0 ? 0 : (page - 1) * PAGE_SIZE + 1;
  const rangeEnd = Math.min(total, page * PAGE_SIZE);

  const resetFilters = () => {
    setSearchInput("");
    setDebouncedQuery("");
    setSeverity("");
    setPriority("");
    setStatus("");
    setSort("newest");
    setPage(1);
  };

  const openComplaint = async (id: number, trigger: HTMLButtonElement) => {
    lastTriggerRef.current = trigger;
    setError("");
    try {
      setSelected(await getComplaint(id));
    } catch (err) {
      setError(extractErrorMessage(err));
    }
  };

  const closeModal = () => {
    setSelected(null);
    window.setTimeout(() => lastTriggerRef.current?.focus(), 0);
  };

  const handleUpdated = (updated: ComplaintRead) => {
    setSelected(updated);
    setItems((prev) => prev.map((item) => (item.id === updated.id ? updated : item)));
    void loadSummary();
  };

  return (
    <main className="demo-inbox">
      <div className="inbox-heading">
        <div>
          <h1>Saved complaints</h1>
          <p className="inbox-subtitle">
            Search, filter, and inspect complaint records, lifecycle history, and AI provenance.
          </p>
        </div>
        <button
          type="button"
          className="btn-secondary-light"
          disabled={busy}
          onClick={() => {
            void refresh();
            void loadSummary();
          }}
        >
          {busy ? "Loading…" : "Refresh"}
        </button>
      </div>

      {summary && (
        <section className="kpi-grid" aria-label="Complaint summary metrics">
          <div className="kpi-card">
            <span>Total complaints</span>
            <strong>{summary.total}</strong>
          </div>
          <div className="kpi-card">
            <span>Open / unresolved</span>
            <strong>{summary.open_unresolved}</strong>
          </div>
          <div className="kpi-card kpi-critical">
            <span>Critical</span>
            <strong>{summary.critical}</strong>
          </div>
          <div className="kpi-card kpi-success">
            <span>Resolved / closed</span>
            <strong>{summary.resolved + summary.closed}</strong>
          </div>
        </section>
      )}

      <section className="filter-toolbar" aria-label="Filter and search complaints">
        <label className="filter-search">
          Search
          <input
            type="search"
            value={searchInput}
            onChange={(e) => setSearchInput(e.target.value)}
            placeholder="ID, product, batch/lot, or customer…"
          />
        </label>
        <label>
          Severity
          <select
            value={severity}
            onChange={(e) => {
              setSeverity(e.target.value as Severity | "");
              setPage(1);
            }}
          >
            <option value="">All</option>
            <option value="Critical">Critical</option>
            <option value="Major">Major</option>
            <option value="Minor">Minor</option>
          </select>
        </label>
        <label>
          Priority
          <select
            value={priority}
            onChange={(e) => {
              setPriority(e.target.value as Priority | "");
              setPage(1);
            }}
          >
            <option value="">All</option>
            <option value="High">High</option>
            <option value="Medium">Medium</option>
            <option value="Low">Low</option>
          </select>
        </label>
        <label>
          Status
          <select
            value={status}
            onChange={(e) => {
              setStatus(e.target.value as ComplaintStatus | "");
              setPage(1);
            }}
          >
            <option value="">All</option>
            <option value="Pending Triage">Pending Triage</option>
            <option value="Under Investigation">Under Investigation</option>
            <option value="Resolved">Resolved</option>
            <option value="Closed">Closed</option>
          </select>
        </label>
        <label>
          Sort
          <select
            value={sort}
            onChange={(e) => {
              setSort(e.target.value as ComplaintSort);
              setPage(1);
            }}
          >
            <option value="newest">Newest first</option>
            <option value="oldest">Oldest first</option>
            <option value="severity_desc">Highest severity</option>
            <option value="priority_desc">Highest priority</option>
          </select>
        </label>
        {hasFilters && (
          <button type="button" className="btn-secondary-light filter-reset" onClick={resetFilters}>
            Reset filters
          </button>
        )}
      </section>

      <div className="inbox-meta" role="status">
        {busy
          ? "Loading complaints…"
          : total === 0
            ? "Showing 0 complaints"
            : `Showing ${rangeStart}–${rangeEnd} of ${total} complaint${total === 1 ? "" : "s"}`}
      </div>

      {error && (
        <p role="alert" className="demo-error">
          {error}
        </p>
      )}

      {!busy && items.length === 0 && !error && (
        <div className="inbox-empty">
          {hasFilters ? "No complaints match your current search or filters." : "No complaints saved yet."}
        </div>
      )}

      <div className="demo-records">
        {items.map((item) => (
          <button
            key={item.id}
            type="button"
            className="demo-record"
            onClick={(event) => void openComplaint(item.id, event.currentTarget)}
          >
            <div className="demo-record-top">
              <strong>Complaint #{item.id} · {item.status}</strong>
              <div className="demo-record-badges">
                <Badge label={item.status} tone={toneFromStatus(item.status)} />
                <Badge
                  label={item.severity || "Unassessed"}
                  tone={toneFromSeverity(item.severity)}
                />
              </div>
            </div>
            <span>{item.description}</span>
            <small>
              {item.product_name || "Unknown product"}
              {item.batch_lot_number ? ` · Lot ${item.batch_lot_number}` : ""}
              {` · ${item.priority || "Unassigned"} priority`}
            </small>
          </button>
        ))}
      </div>

      {totalPages > 1 && (
        <nav className="inbox-pagination" aria-label="Complaint list pagination">
          <button
            type="button"
            className="btn-secondary-light"
            disabled={page <= 1 || busy}
            onClick={() => setPage((p) => Math.max(1, p - 1))}
          >
            Previous
          </button>
          <span>
            Page {page} of {totalPages}
          </span>
          <button
            type="button"
            className="btn-secondary-light"
            disabled={page >= totalPages || busy}
            onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
          >
            Next
          </button>
        </nav>
      )}

      {selected && (
        <ComplaintDetailModal
          complaint={selected}
          userRole={userRole}
          onClose={closeModal}
          onUpdated={handleUpdated}
        />
      )}
    </main>
  );
}
