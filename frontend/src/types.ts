export interface SourceRef {
  path?: string; title?: string; page?: number;
  section_title_clean?: string; section_heading?: string; score?: number;
}
export interface ExternalSource { title?: string; url?: string; snippet?: string; }
export interface ChatMessage {
  id: string; role: 'user' | 'assistant'; content: string;
  thinking?: boolean; sources?: SourceRef[]; external_sources?: ExternalSource[];
}
export interface Conversation {
  conversation_id: string; title?: string; messages?: number; updated_at?: number; pinned?: boolean;
}
export interface IndexFailure { rel_path: string; error?: string; }
export interface FolderInfo { scope: string; files: number; last_used?: number; }
export interface SettingsPayload { auto_clean_days?: number; ttl_days?: number; folders?: FolderInfo[]; }
export interface ProviderPreset { kind: string; name: string; base_url: string; }
export interface ProviderItem {
  id: string; name: string; kind: string; base_url: string;
  requires_api_key?: boolean; has_api_key?: boolean; stored_api_key?: boolean; env_configured?: boolean;
}
export interface ModelItem { ref: string; type: 'language' | 'vision' | 'embedding' | string; }
export interface DiscoveredModel {
  id: string; type: string; registered?: boolean; ref?: string;
  context_window?: number | null; _selected?: boolean;
}
export interface ProviderDefaults {
  generation?: string[]; utility?: string[]; vision?: string[]; embedding?: string;
}
export interface ProviderState {
  presets?: ProviderPreset[]; providers?: ProviderItem[]; models?: ModelItem[];
  defaults?: ProviderDefaults; embedding_dim?: number | null;
  active_collection?: string | null; needs_sync?: boolean;
}
export interface CustomField { key: string; value: string; }
export interface DocumentPreset {
  id: string; name: string; description?: string;
  default_sections?: string[]; default_fields?: CustomField[];
}
export interface DocImage { url: string; caption?: string; file_name?: string; path?: string; }
export interface SlideThemeColors {
  bg: string; surface: string; text: string; muted: string;
  accent: string; border: string; accent_text: string;
}
export interface SlideTheme { id: string; name: string; colors: SlideThemeColors; }
export interface SlideItem {
  layout?: string; heading?: string; subtitle?: string; bullets?: string[];
  left_title?: string; left_bullets?: string[]; right_title?: string; right_bullets?: string[];
  image_url?: string; caption?: string;
  table?: { headers?: string[]; rows?: string[][] }; speaker_notes?: string;
}
export interface SlideDeck { title?: string; slides: SlideItem[]; }
export type StatusFn = (msg: string, isErr?: boolean) => void;
