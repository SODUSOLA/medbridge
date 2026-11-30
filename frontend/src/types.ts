export type Step = { key: string; label: string; state: 'done' | 'current' | 'upcoming' | 'not_reached'; at: string | null }
export type TEvent = { event_type: string; actor_type: string; facility_name: string | null; note: string | null; expected_arrival: string | null; created_at: string }
export type Transfer = {
  id: string; kind: string; status: string; item_name: string; item_id: string; quantity: number; created_via: string
  donor: { id: string; name: string }; receiver: { id: string; name: string }; my_side: 'donor' | 'receiver'
  expires_at: string | null; created_at: string; status_reason: string | null
  fulfilment_stage: string | null; expected_arrival: string | null; overdue: boolean; overdue_note: string | null
  steps: Step[]; terminal: { key: string; label: string; at: string | null } | null; events: TEvent[]
  next_actions: string[]; tracking_label: string; safe_note?: string
  lines: { batch_number: string; expiry_date: string; nafdac_reg_no: string; storage_declaration: string; packaging_condition: string; quantity: number }[]
  donor_calc?: Forecast
}
export type Forecast = {
  item_id: string; item_name: string; status: string; records_used: number; usable: number; reserved: number; available: number
  daily_forecast: number | null; days_of_cover: number | null; lead_time_days: number | null; safety_days: number | null
  target_days: number | null; warning: boolean; incoming: number; incoming_later: number; incoming_overdue: number; stockout_date: string | null; need: number; open_inbound: number; remaining_to_request: number
  protected: number | null; safe_to_share: number; offerable: number
  demand_factor?: number; need_without_outlook?: number; base_daily?: number | null; illness_note?: string | null
}
export type Batch = {
  id: string; item_id: string; item_name: string; batch_number: string | null; nafdac_reg_no: string | null; expiry_date: string | null
  days_to_expiry: number | null; expired: boolean; status: string; quantity_on_hand: number; quantity_reserved: number
  packaging_condition: string; storage_declaration: string | null; ineligible_reasons: string[]; at_risk_units: number | null; at_risk_source?: string | null
}
export type AgentRun = {
  id: string; goal: string; mode: 'ai' | 'rules'; status: string; trigger?: 'user' | 'worker'
  steps: { n: number; tool: string; args: Record<string, unknown>; ok: boolean; result: Record<string, unknown> }[]
  summary: { mode_label: string; actions: string[]; requests_created: { transfer_id: string; counterparty: string; quantity: number }[]
    uncovered_after_search: number | null; procurement_draft_quantity: number | null; fallback_reason: string | null; approval_note: string }
  created_at: string
}
export type Disposition = {
  id: string; batch_id: string | null; description: string; category: string; quantity: number; unit: string
  rule_code: string; rule_text: string; suggested_route: string; allowed_routes: string[]; confirmed_route: string | null
  status: string; change_reason: string | null; handler: { id: string; name: string } | null; certificate_reference: string | null
  created_at: string; confirmed_at: string | null; handed_over_at: string | null; closed_at: string | null
}
export type Donors = { candidates: { facility_id: string; name: string; distance_km: number; offerable: number }[]
  plan: { facility_id: string; name: string; distance_km: number; quantity: number }[]; covered: number; uncovered: number
  distance_note: string; quantity_note: string; registration_note: string }
