export type CallMode = "simulate" | "test" | "live";

export interface CallSummary {
  id: string;
  lead_id: string;
  external_id: string;
  lead_name: string;
  phone_e164: string | null;
  email: string | null;
  country: string | null;
  region: string;
  programme: string | null;
  source: string | null;
  type: string;
  attempt: number;
  status: string;
  scheduled_at: string;
  started_at: string | null;
  ended_at: string | null;
  block_reason: string | null;
  outcome: string | null;
  summary: string | null;
  main_concern: string | null;
  start_timeline: string | null;
  next_step: string;
  duration_seconds: number | null;
  cost_usd: number | null;
  followed_up_at: string | null;
  followed_up_by: string | null;
  crm_synced_at: string | null;
  crm_attempts: number;
  crm_last_error: string | null;
}

export interface TranscriptLine {
  speaker: string;
  text: string;
}

export interface CallDetail extends CallSummary {
  transcript: TranscriptLine[] | null;
  recording_url: string | null;
  disconnection_reason: string | null;
  provider_call_id: string | null;
  wants_booking_link: boolean | null;
  callback_at: string | null;
  do_not_call: boolean;
}

export interface HealthData {
  call_mode: CallMode;
  paused: boolean;
  pause_reason: string | null;
  database: { ok: boolean };
  worker: { ok: boolean; last_heartbeat_at: string | null };
  crm_inbound: { last_event_at: string | null };
  crm_outbound: {
    configured: boolean;
    status: "connected" | "waiting" | "not_connected";
    last_delivered_at: string | null;
    pending_count: number;
  };
  payments: { last_event_at: string | null };
  retell: { last_event_at: string | null };
}

export interface OverviewData {
  call_mode: CallMode;
  paused: boolean;
  pause_reason: string | null;
  queue_count: number;
  kpis: {
    calls_made: number;
    connected_count: number;
    connected_pct: number | null;
    interested_count: number;
    asked_person_count: number;
    avg_connected_minutes: number | null;
    followups_waiting: number;
    cost_per_call_usd: number | null;
    cost_per_connected_usd: number | null;
  };
  outcomes: Array<{ outcome: string; count: number }>;
  health: HealthData;
}

export interface PaginatedResponse<T> {
  page: number;
  page_size: number;
  total: number;
  items: T[];
}

export interface QueueData {
  paused: boolean;
  max_lines: number;
  active: CallSummary[];
  blocked: CallSummary[];
}

export interface EventRow {
  id: string;
  direction: string;
  name: string;
  person: string | null;
  result: string;
  is_problem: boolean;
  created_at: string;
}

export interface SettingsData {
  call_mode: CallMode;
  paused: boolean;
  pause_reason: string | null;
  max_lines: number;
  eu_start: string;
  eu_end: string;
  na_start: string;
  na_end: string;
  enabled_countries: string[];
  max_attempts: number;
  phone_rates: Record<string, number>;
  opening_line: string;
}
