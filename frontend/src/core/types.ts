import type {RingBuffer} from './ringBuffer'
import type {CompiledExpr} from './mathExpr'
export interface Spec{
 name:string
 address:string
 size:number
 type:string
 uid?:string
 bitOffset?:number
 bitSize?:number
 access?:string
 readAction?:string
 modifiedWriteValues?:string
 enums?:Record<string,string>
 inferredType?:boolean
 stale?:boolean
 formula?:string
 unit?:string
 format?:string
}
export interface SymbolNode extends Spec{
 address_num:number
 offset:number
 is_struct:boolean
 children:SymbolNode[]
}
export interface SVDField{
 name:string
 description?:string
 access:string
 readAction?:string
 modifiedWriteValues?:string
 bitOffset:number
 bitWidth:number
 enumeratedValues?:{name:string;value:number;description?:string}[]
}
export interface SVDRegister extends Spec{
 shortName:string
 description?:string
 resetValue:string
 fields:SVDField[]
 offset:number
 address_num:number
}
export interface SVDPeripheral{
 name:string
 group?:string
 description?:string
 baseAddress:string
 baseAddress_num:number
 registers:SVDRegister[]
}
export interface ChannelInfo{chId:string;name:string;uid?:string}
export interface StreamChannel extends ChannelInfo{
 buf:RingBuffer
 color:string
 formula:string
 unit:string
 calc:CompiledExpr
 value?:number
 lastCalc?:number
 prevSampleT?:number
 min:number
 max:number
}
export type AckStatus='pending'|'verified'|'unverified'|'mismatch'|'failed'
export interface WatchVar extends StreamChannel{
 uid:string
 spec:Spec
 rawBits?:bigint
 ack?:string
 ackStatus?:AckStatus
 failed?:boolean
}
export interface RttControlBlock{address:string;address_num:number;size:number}
export interface RttChannelInfo{index:number;name:string;size:number;flags:number;role:'console'|'stream';suggested_labels:string[]}
export interface RttScanInfo{found:boolean;cb_address?:string;ram_start?:string;ram_size?:string;polling_interval_ms?:number;up_channels:RttChannelInfo[];down_channels:{index:number;name:string;size:number;flags:number}[]}
export type RawSource='rtt_console'|'rtt_stream'|'serial'
export interface RawChunk{id:number;source:RawSource;dir:'rx'|'tx';ts:number;wallTs:number;bytes:Uint8Array;text:string}
export interface RawSourceStat{rxBytes:number;txBytes:number;rxBps:number;droppedPreview:number}
export interface StreamStats{dropped_queue:number;dropped_seq:number;mismatch_count:number;detected_channels:number;ws_gaps:number}
export type Config=Record<string,string>
export interface Layout{kind:string;x:number;y:number;w:number;h:number;fold:boolean;max:boolean;snapped?:boolean;restore?:{x:number;y:number;w:number;h:number};cfg:Config}
export interface WorkspaceSummary{name:string;mtime:number;size:number;var_count:number;panel_count:number;rate:number;elf_name:string;target:string;valid:boolean}
export interface WorkspaceState{schemaVersion?:number;elfPath?:string;svdPath?:string;vars:Spec[];layout:Layout[];rate:number;height:number;settings:Config}
export interface UserPluginFile{filename:string;url:string;mtime:number;size:number}
export interface RecordingStatus{running:boolean;filename:string;path:string;source:string;elapsed_s:number;samples_written:number;bytes_written:number;chunks_written:number;dropped_samples:number;error?:string}
export interface RecordingSummary{filename:string;path:string;size:number;mtime:number;valid_chunks:number;truncated_tail:boolean;watch_samples:number;rtt_samples:number;serial_samples:number;total_samples:number;gap_events:number;duration_s:number;valid:boolean;error?:string}
export interface ReplayStatus{running:boolean;filename:string;path:string;speed:number;loop?:boolean;demo?:boolean;progress:number;samples_sent:number;total_samples:number;truncated_tail:boolean;error?:string}
export interface ExternalPluginError{filename:string;error:string}
export interface ChannelSnapshot{chId:string;name:string;color:string;unit:string;value:number;min:number;max:number;isStream:boolean;writable:boolean;address?:string;type?:string}
export interface PluginAPI{
 sdkVersion:string
 channels():ChannelSnapshot[]
 find(idOrName:string):ChannelSnapshot|undefined
 latest(idOrName:string):number
 history(idOrName:string,maxPoints?:number):{t:number;v:number}[]
 range(idOrName:string,spanSec:number):{t:number;v:number}[]
 write(idOrName:string,value:number,immediate?:boolean):'sent'|'queued'
 dataVersion():number
 status():{online:boolean;driver:string;targetState:string;sampling:boolean;stream:string;actualWatchHz:number;actualStreamHz:number}
 chart(root:HTMLElement,cfg:Config):{tools:HTMLElement;canvas:HTMLCanvasElement;pick:(key:string,index?:number,label?:string,optional?:boolean)=>string;field:(key:string,label:string,value:number|string)=>string;select:(key:string,values:(number|string)[])=>string;life:(setup:()=>void,draw:(c:CanvasRenderingContext2D,w:number,h:number)=>void,change?:(key:string)=>void)=>Instance}
 draw:{line:(c:CanvasRenderingContext2D,color:string,x:number,y:number,X:number,Y:number,width?:number)=>void;text:(c:CanvasRenderingContext2D,t:string,x:number,y:number,color?:string,align?:CanvasTextAlign,size?:number)=>void;grid:(c:CanvasRenderingContext2D,w:number,h:number)=>void;trail:(c:CanvasRenderingContext2D,points:number[][],color:string)=>void}
 fmt(n:number,d?:number):string
 esc(v:unknown):string
 markDirty():void
 toast(message:string,error?:boolean):void
 log(message:string):void
 theme:{bg:string;panel:string;elevated:string;border:string;borderStrong:string;text:string;textSecondary:string;textMuted:string;blue:string;blueSoft:string;green:string;orange:string;cyan:string;red:string;purple:string;palette:string[]}
}
export interface Instance{onInit():void;onChannelsChanged():void;onRender():void;onResize():void;onDestroy():void}
export interface PluginManifest{
 kind:string
 title:string
 description:string
 version?:string
 author?:string
 iconSvg?:string
 continuousRender?:boolean
 builtin?:boolean
 sourceFile?:string
 sourceUrl?:string
 create:(root:HTMLElement,cfg:Config,api?:PluginAPI)=>Partial<Instance>|Instance
}
export interface TargetInfo{id:string;vendor:string;label:string;source:'openocd'|'builtin'|'user'}
export interface DapProbeInfo{selector:string;product:string;serial:string;interface_name?:string;max_packet_size:number;usb_speed:string}
export interface Env{stm32_targets:string[];targets?:TargetInfo[];targets_dir?:string;svd_files:{name:string;path:string}[];serial_ports:{device:string;description:string}[];openocd_path:string|null;openocd_source?:'bundled'|'env'|'system'|'missing';jlink_dll:string|null;dap_probes?:DapProbeInfo[];libusb_path?:string|null}
export type OwnershipMode='auto'|'managed'|'external'|'stream_only'
export type Driver='openocd_tcl'|'cmsis_dap_native'|'jlink'|'openocd_telnet'|'gdb_rsp'
export type Protocol='justfloat'|'cortex_seq'|'firewater'|'custom_bin'|'raw_text'
export type Command={cmd:'get_env'|'disconnect_debugger'|'stop_sampling'|'stop_stream'|'stop_serial'|'openocd_stop'|'read_registers'|'list_workspaces'|'list_plugins'|'open_plugins_dir'|'stop_rtt_console'|'reset_target'|'resume_target'|'clear_elf'|'stop_recording'|'list_recordings'|'open_recordings_dir'|'stop_replay'}|
{cmd:'start_recording';name?:string;path?:string;source?:'all'|'rtt'|'serial'|'watch'}|
{cmd:'delete_recording';filename:string}|
{cmd:'start_replay';filename?:string;path?:string;speed?:number;loop?:boolean;demo?:boolean}|
{cmd:'set_ownership_mode';mode:OwnershipMode}|
{cmd:'start_serial';serial_port:string;baudrate:number;protocol:Protocol;channels?:string[];sample_rate_hz?:number}|
{cmd:'send_raw';target:RawSource;data:string;is_hex?:boolean;append_crlf?:boolean}|
{cmd:'set_raw_preview';enabled:boolean}|
{cmd:'import_plugin';path?:string;filename?:string;content?:string}|{cmd:'delete_plugin';filename:string}|
{cmd:'reconnect_all';ocd?:{interface:string;target:string;speed_khz:number};conn?:{driver:Driver;host?:string;port?:number;speed_khz?:number;device?:string;ownership_mode?:OwnershipMode};was_sampling?:boolean}|
{cmd:'set_watch';vars:Spec[]}|{cmd:'start_sampling';rate:number}|({cmd:'write_var';value:number;reqId?:number}&Spec)|
{cmd:'connect_debugger';driver:Driver;host?:string;port?:number;speed_khz?:number;device?:string;ownership_mode?:OwnershipMode}|
{cmd:'openocd_launch';interface:string;target:string;speed_khz:number;enable_rtt?:boolean;rtt_ram_start?:string;rtt_ram_size?:string;rtt_port?:number;tcl_port?:number;telnet_port?:number;gdb_port?:number;rtt_channel?:number;rtt_polling_interval_ms?:number}|
{cmd:'scan_rtt';ram_start:string;ram_size:string;polling_interval_ms:number}|
{cmd:'start_rtt_console';source?:'rtt_tcp'|'jlink_rtt_tcp'|'jlink_rtt_native'|'dap_rtt_native';host?:string;port:number;channel:number;ram_start?:string;ram_size?:string;polling_interval_ms?:number}|
{cmd:'start_stream';source:'rtt_tcp'|'jlink_rtt_tcp'|'jlink_rtt_native'|'dap_rtt_native'|'serial';channels:string[];protocol:Protocol;host?:string;port?:number;serial_port?:string;baudrate?:number;sample_rate_hz?:number;rtt_channel?:number;rtt_scan_config?:{ram_start:string;ram_size:string;channel:number;polling_interval_ms:number};rtt_auto_config?:{ram_start:string;ram_size:string;channel:number;polling_interval_ms:number}}|
{cmd:'parse_elf';path?:string;b64data?:string;filename?:string}|{cmd:'parse_svd';path:string}|{cmd:'save_workspace';name:string;payload:WorkspaceState}|{cmd:'load_workspace';name:string}|{cmd:'delete_workspace';name:string}|{cmd:'rename_workspace';old_name:string;new_name:string}|{cmd:'export_workspace';name:string}|{cmd:'import_workspace';path?:string;filename?:string;content?:string;name?:string;overwrite?:boolean;auto_load?:boolean}
export type ServerEvent=({error?:string})&(
{type:'connection_status';driver:string;connected:boolean;mode:string;target_state?:string;ownership_mode?:OwnershipMode;session_state?:string;capabilities:{live_write:boolean;rtt:boolean;registers:boolean}}|
{type:'stream_status';source:string;protocol:Protocol;running:boolean;sample_rate_hz?:number;channels:ChannelInfo[]}|
{type:'serial_status';running:boolean;port:string;baudrate:number;protocol:Protocol;sample_rate_hz?:number;channels:ChannelInfo[]}|
{type:'raw_data';chunks:{source:RawSource;dir:'rx'|'tx';ts:number;b64:string;total_rx:number;total_tx:number;dropped:number}[]}|
{type:'raw_sent';ok:boolean;target:RawSource;bytes:number}|
({type:'rtt_channels'}&RttScanInfo)|
{type:'rtt_console_status';running:boolean;channel:number;port:number}|
{type:'stream_stats';dropped_queue:number;dropped_seq:number;mismatch_count:number;detected_channels:number}|
{type:'stream_diag';protocol:string;expected_channels:number;detected_channels:number;mismatch_count:number;dropped_seq:number;message:string}|
{type:'openocd_status';running:boolean;pid?:number;exit_code?:number;command?:string[]}|{type:'sampling_status';running:boolean;rate?:number}|
{type:'watch_ack';ok?:boolean;count:number;blocks:number;mmio_blocks:number;skipped_unsafe?:number}|
{type:'watch_synced';vars:Spec[]}|
{type:'write_ack';reqId?:number;address:string;ok:boolean;status?:AckStatus;readback_value?:number|null;readback_raw?:string}|
{type:'cpu_registers';registers:Config;warning?:string}|{type:'openocd_log';level:string;text:string}|{type:'rtt_text';text:string}|{type:'serial_text';text:string}|
{type:'elf_symbols'|'elf_reloaded';symbols:SymbolNode[];count:number;path:string;rtt_cb?:RttControlBlock|null;sections:{name:string;address:string;size:number;writable:boolean}[]}|
{type:'svd_peripherals';peripherals:SVDPeripheral[];device:string;path:string}|({type:'env_info'}&Env)|
{type:'workspaces_list';names:string[];items?:WorkspaceSummary[]}|{type:'workspace_saved';name:string;path:string}|{type:'workspace_data';name:string;payload:WorkspaceState}|{type:'workspace_deleted';name:string}|{type:'workspace_renamed';old_name:string;new_name:string}|{type:'workspace_export_data';name:string;payload:WorkspaceState}|{type:'workspace_imported';name:string;original_name:string;renamed:boolean;path:string}|
{type:'plugins_list';dir:string;items:UserPluginFile[]}|{type:'plugin_imported';filename:string;path:string}|{type:'plugin_deleted';filename:string}|
({type:'recording_status'}&RecordingStatus)|{type:'recordings_list';dir:string;items:RecordingSummary[]}|{type:'recording_deleted';filename:string}|({type:'replay_status'}&ReplayStatus)|
{type:'error'|'elf_error';message:string;scope?:string}|{type:'notice';message:string})
declare global{
 interface Window{
  __onWindowState?:(maximized:boolean)=>void
  CortexScope?:{sdkVersion:string;api:PluginAPI}
  pywebview?:{
   api:{
    start_drag():Promise<boolean>
    toggle_maximize():Promise<boolean>
    is_maximized():Promise<boolean>
    minimize():Promise<void>
    close():Promise<void>
    set_theme?(isDark:boolean,bg:number,border:number,hover:number,pressed:number,glyph:number,glyphInactive:number):Promise<boolean>
    pick_elf_file():Promise<string>
    pick_svd_file():Promise<string>
    pick_workspace_file():Promise<string>
    pick_plugin_file():Promise<string>
    pick_recording_file?():Promise<string>
    save_text_file(name:string,data:string,label?:string):Promise<string>
    open_save_file(name:string,label?:string):Promise<{handle:string;path:string}>
    write_save_chunk(handle:string,text:string):Promise<boolean>
    close_save_file(handle:string):Promise<string>
   }
  }
 }
}
