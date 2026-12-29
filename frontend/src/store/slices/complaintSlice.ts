/**
 * Owns the actual form-of-record: the editable field values (whether
 * populated by AI extraction or typed by hand) and the save lifecycle.
 * `populateFromExtraction` and manual `updateField` calls both write to the
 * same `fields` object — from the form's perspective there's no difference
 * between "AI filled this" and "I typed this" once it's in state, which is
 * exactly the point: the human can freely overwrite AI output.
 */

import { createAsyncThunk, createSlice, type PayloadAction } from "@reduxjs/toolkit";
import { extractErrorMessage, saveComplaint } from "../../api/client";
import type { ComplaintCreatePayload, ComplaintRead, ExtractedFields } from "../../types/complaint";
import { emptyComplaintFields } from "../../types/complaint";

export type SaveStatus = "idle" | "saving" | "saved" | "error";

function generateIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `cms-${Date.now()}-${Math.random().toString(36).slice(2, 12)}`;
}

interface ComplaintState {
  fields: ExtractedFields;
  saveStatus: SaveStatus;
  savedComplaint: ComplaintRead | null;
  errorMessage: string | null;
  idempotencyKey: string | null;
}

const initialState: ComplaintState = {
  fields: emptyComplaintFields(),
  saveStatus: "idle",
  savedComplaint: null,
  errorMessage: null,
  idempotencyKey: null,
};

export const submitComplaint = createAsyncThunk<
  ComplaintRead,
  { extractionId?: string | null },
  { state: { complaint: ComplaintState }; rejectValue: string }
>("complaint/submit", async ({ extractionId }, { getState, rejectWithValue }) => {
  const { fields, idempotencyKey } = getState().complaint;

  if (!fields.product_name || !fields.batch_lot_number || !fields.description) {
    return rejectWithValue("Product name, batch/lot number, and description are required.");
  }

  const payload: ComplaintCreatePayload = {
    product_name: fields.product_name,
    product_strength_grade: fields.product_strength_grade,
    batch_lot_number: fields.batch_lot_number,
    description: fields.description,
    complaint_source: fields.complaint_source,
    customer_name: fields.customer_name,
    complaint_type: fields.complaint_type,
    complaint_date: fields.complaint_date,
    manufacturing_date: fields.manufacturing_date,
    expiry_date: fields.expiry_date,
    quantity_affected: fields.quantity_affected,
    severity: fields.initial_severity,
    priority: fields.priority,
    extraction_id: extractionId ?? null,
  };

  try {
    return await saveComplaint(payload, idempotencyKey);
  } catch (err) {
    return rejectWithValue(extractErrorMessage(err));
  }
});

const complaintSlice = createSlice({
  name: "complaint",
  initialState,
  reducers: {
    populateFromExtraction: (state, action: PayloadAction<ExtractedFields>) => {
      state.fields = action.payload;
      state.idempotencyKey = generateIdempotencyKey();
    },
    updateField: (state, action: PayloadAction<{ field: keyof ExtractedFields; value: string | number | null }>) => {
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      (state.fields as any)[action.payload.field] = action.payload.value;
      // Rotate idempotency key when the reviewer edits the payload so a
      // revised submission is treated as a distinct request, not a 409 conflict.
      state.idempotencyKey = generateIdempotencyKey();
    },
    resetForm: (state) => {
      state.fields = emptyComplaintFields();
      state.saveStatus = "idle";
      state.savedComplaint = null;
      state.errorMessage = null;
      state.idempotencyKey = null;
    },
  },
  extraReducers: (builder) => {
    builder
      .addCase(submitComplaint.pending, (state) => {
        if (!state.idempotencyKey) {
          state.idempotencyKey = generateIdempotencyKey();
        }
        state.saveStatus = "saving";
        state.errorMessage = null;
      })
      .addCase(submitComplaint.fulfilled, (state, action) => {
        state.saveStatus = "saved";
        state.savedComplaint = action.payload;
      })
      .addCase(submitComplaint.rejected, (state, action: PayloadAction<string | undefined>) => {
        state.saveStatus = "error";
        state.errorMessage = action.payload ?? "Failed to save complaint";
      });
  },
});

export const { populateFromExtraction, updateField, resetForm } = complaintSlice.actions;
export default complaintSlice.reducer;
