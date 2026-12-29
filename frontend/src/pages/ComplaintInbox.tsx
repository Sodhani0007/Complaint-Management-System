import { useCallback, useEffect, useRef, useState } from "react";
import {
  extractErrorMessage,
  getCachedComplaintList,
  getCachedComplaintSummary,
  getComplaint,
  getComplaintSummary,
  isRequestCanceled,
  listComplaints,
} from "../api/client";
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
  const initialQuery = {
    page: 1,
    page_size: PAGE_SIZE,
    q: "",
    severity: "" as Severity | "",
    priority: "" as Priority | "",
    status: "" as ComplaintStatus | "",
    sort: "newest" as ComplaintSort,
  };
  const initialListCache = getCachedComplaintList(initialQuery);
  const initialSummaryCache = getCachedComplaintSummary();

  const [items, setItems] = useState<ComplaintRead[]>(initialListCache?.value.items ?? []);
  const [total, setTotal] = useState(initialListCache?.value.total ?? 0);
  const [summary, setSummary] = useState<ComplaintSummary | null>(
    initialSummaryCache?.value ?? null
  );
  const [selected, setSelected] = useState<ComplaintRead | null>(null);
  const [modalRefreshing, setModalRefreshing] = useState(false);
  const [modalRefreshError, setModalRefreshError] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [hasLoadedOnce, setHasLoadedOnce] = useState(Boolean(initialListCache));

  const [searchInput, setSearchInput] = useState("");
  const [debouncedQuery, setDebouncedQuery] = useState("");
  const [severity, setSeverity] = useState<Severity | "">("");
  const [priority, setPriority] = useState<Priority | "">("");
  const [status, setStatus] = useState<ComplaintStatus | "">("");
  const [sort, setSort] = useState<ComplaintSort>("newest");
  const [page, setPage] = useState(1);

  const lastTriggerRef = useRef<HTMLButtonElement | null>(null);
  const isFirstSearchEffect = useRef(true);
  const listAbortRef = useRef<AbortController | null>(null);
  const summaryAbortRef = useRef<AbortController | null>(null);
  const detailAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    if (isFirstSearchEffect.current) {
      isFirstSearchEffect.current = false;
      return;
    }
    const timer = window.setTimeout(() => {
      setDebouncedQuery(searchInput.trim());
      setPage(1);
    }, 300);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  useEffect(() => {
    return () => {
      listAbortRef.current?.abort();
      summaryAbortRef.current?.abort();
      detailAbortRef.current?.abort();
    };
  }, []);

  const loadSummary = useCallback(async (force = false) => {
    if (!force) {
      const cached = getCachedComplaintSummary();
      if (cached) {
        setSummary(cached.value);
        if (!cached.stale) return;
      }
    }
    summaryAbortRef.current?.abort();
    const controller = new AbortController();
    summaryAbortRef.current = controller;
    try {
      const result = await getComplaintSummary(controller.signal);
      if (summaryAbortRef.current === controller) {
        setSummary(result);
      }
    } catch (err) {
      if (isRequestCanceled(err)) return;
      // Non-fatal: list view still reports errors explicitly.
    }
  }, []);

  const refresh = useCallback(
    async (force = false) => {
      const query = {
        page,
        page_size: PAGE_SIZE,
        q: debouncedQuery,
        severity,
        priority,
        status,
        sort,
      };
      if (!force) {
        const cached = getCachedComplaintList(query);
        if (cached) {
          setItems(cached.value.items);
          setTotal(cached.value.total);
          setHasLoadedOnce(true);
          if (!cached.stale) {
            setError("");
            setBusy(false);
            return;
          }
        }
      }

      listAbortRef.current?.abort();
      const controller = new AbortController();
      listAbortRef.current = controller;
      setBusy(true);
      setError("");
      try {
        const result = await listComplaints(query, controller.signal);
        if (listAbortRef.current === controller) {
          setItems(result.items);
          setTotal(result.total);
          setHasLoadedOnce(true);
        }
      } catch (err) {
        if (isRequestCanceled(err)) return;
        if (listAbortRef.current === controller) {
          setError(extractErrorMessage(err));
        }
      } finally {
        if (listAbortRef.current === controller) {
          setBusy(false);
        }
      }
    },
    [page, debouncedQuery, severity, priority, status, sort]
  );

  useEffect(() => {
    void refresh(false);
  }, [refresh]);

  useEffect(() => {
    void loadSummary(false);
  }, [loadSummary]);

  const hasFilters = Boolean(debouncedQuery || severity || priority || status || sort !== "newest");
  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const rangeStart = total === 0 ? 0 : (page - 1) * PAGE_SIZE + 1;
  const rangeEnd = Math.min(total, page * PAGE_SIZE);
  const showInitialSkeleton = busy && !hasLoadedOnce && items.length === 0;

  const resetFilters = () => {
    setSearchInput("");
    setDebouncedQuery("");
    setSeverity("");
    setPriority("");
    setStatus("");
    setSort("newest");
    setPage(1);
  };

  const openComplaint = (item: ComplaintRead, trigger: HTMLButtonElement) => {
    lastTriggerRef.current = trigger;
    setError("");
    setModalRefreshError("");
    // Open immediately from the list row already in memory, then sync latest in background.
    setSelected(item);

    detailAbortRef.current?.abort();
    const controller = new AbortController();
    detailAbortRef.current = controller;
    setModalRefreshing(true);
    void (async () => {
      try {
        const latest = await getComplaint(item.id, controller.signal);
        if (detailAbortRef.current === controller) {
          setSelected((prev) => {
            if (!prev || prev.id !== latest.id) return prev;
            if (prev.version === latest.version && prev.updated_at === latest.updated_at) return prev;
            return latest;
          });
          setItems((prev) => prev.map((row) => (row.id === latest.id ? latest : row)));
        }
      } catch (err) {
        if (isRequestCanceled(err)) return;
        if (detailAbortRef.current === controller) {
          setModalRefreshError(extractErrorMessage(err));
        }
      } finally {
        if (detailAbortRef.current === controller) {
          setModalRefreshing(false);
        }
      }
    })();
  };

  const closeModal = useCallback(() => {
    detailAbortRef.current?.abort();
    setModalRefreshing(false);
    setModalRefreshError("");
    setSelected(null);
    window.setTimeout(() => lastTriggerRef.current?.focus(), 0);
  }, []);

  const handleUpdated = useCallback(
    (updated: ComplaintRead) => {
      setSelected(updated);
      setItems((prev) => prev.map((item) => (item.id === updated.id ? updated : item)));
      void loadSummary(true);
    },
    [loadSummary]
  );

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
            void refresh(true);
            void loadSummary(true);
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

      {showInitialSkeleton && (
        <div className="demo-records" aria-label="Loading complaints" aria-busy="true">
          {[0, 1, 2].map((n) => (
            <div key={n} className="skeleton-card">
              <div className="skeleton-line short" />
              <div className="skeleton-line" />
              <div className="skeleton-line medium" />
            </div>
          ))}
        </div>
      )}

      {!busy && hasLoadedOnce && items.length === 0 && !error && (
        <div className="inbox-empty">
          {hasFilters ? "No complaints match your current search or filters." : "No complaints saved yet."}
        </div>
      )}

      {items.length > 0 && (
        <div className={`demo-records${busy ? " is-refreshing" : ""}`} aria-busy={busy}>
          {items.map((item) => (
            <button
              key={item.id}
              type="button"
              className="demo-record"
              onClick={(event) => openComplaint(item, event.currentTarget)}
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
      )}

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
          refreshing={modalRefreshing}
          refreshError={modalRefreshError}
          onClose={closeModal}
          onUpdated={handleUpdated}
        />
      )}
    </main>
  );
}
