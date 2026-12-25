import type {RingBuffer} from './ringBuffer'
export interface Spec{name:string;address:string;size:number;type:string;bitOffset?:number;bitSize?:number;access?:string;formula?:string;unit?:string;format?:string}
export interface SymbolNode extends Spec{address_num:number;offset:number;is_struct:boolean;children:SymbolNode[]}
export interface SVDField{name:string;description:string;access:string;bitOffset:number;bitWidth:number;enumeratedValues:{name:string;value:number;description:string}[]}
export interface SVDRegister extends Spec{shortName:string;description:string;resetValue:string;fields:SVDField[];offset:number;address_num:number}
export interface SVDPeripheral{name:string;group:string;description:string;baseAddress:string;baseAddress_num:number;registers:SVDRegister[]}
export interface ChannelInfo{chId:string;name:string}
export interface StreamChannel extends ChannelInfo{buf:RingBuffer;color:string}
export interface WatchVar extends StreamChannel{spec:Spec;calc:(x:number)=>number;rawBits?:bigint;value?:number;min:number;max:number;ack?:string;failed?:boolean}
export type Config=Record<string,string>
export interface Layout{kind:string;x:number;y:number;w:number;h:number;fold:boolean;max:boolean;cfg:Config}
export interface WorkspaceState{vars:Spec[];layout:Layout[];rate:number;height:number;settings:Config}
export interface Instance{onInit():void;onChannelsChanged():void;onRender():void;onResize():void;onDestroy():void}
export interface PluginManifest{kind:string;title:string;description:string;create:(root:HTMLElement,cfg:Config)=>Instance}
export interface Env{stm32_targets:string[];svd_files:{name:string;path:string}[];serial_ports:{device:string;description:string}[];openocd_path:string|null;jlink_dll:string|null}
export type Driver='openocd_tcl'|'openocd_telnet'|'gdb_rsp'|'jlink'
export type Protocol='justfloat'|'firewater'|'custom_bin'|'raw_text'
export type Command={cmd:'get_env'|'disconnect_debugger'|'stop_sampling'|'stop_stream'|'openocd_stop'|'read_registers'}|
{cmd:'set_watch';vars:Spec[]}|{cmd:'start_sampling';rate:number}|({cmd:'write_var';value:number}&Spec)|
{cmd:'connect_debugger';driver:Driver;host?:string;port?:number;speed_khz?:number;device?:string}|
{cmd:'openocd_launch';interface:string;target:string;speed_khz:number;enable_rtt:boolean;rtt_ram_start:string;rtt_ram_size:string;rtt_port?:number;tcl_port?:number;telnet_port?:number;gdb_port?:number;rtt_channel?:number}|
{cmd:'start_stream';source:'rtt_tcp'|'serial';channels:string[];protocol:Protocol;host?:string;port?:number;serial_port?:string;baudrate?:number;rtt_auto_config?:{ram_start:string;ram_size:string;channel:number}}|
{cmd:'parse_elf';path?:string;b64data?:string;filename?:string}|{cmd:'parse_svd';path:string}|{cmd:'save_workspace';name:string;payload:WorkspaceState}|{cmd:'load_workspace';name:string}
export type ServerEvent=({error?:string})&(
{type:'connection_status';driver:string;connected:boolean;mode:string;capabilities:{live_write:boolean;rtt:boolean;registers:boolean}}|
{type:'stream_status';source:string;protocol:Protocol;running:boolean;channels:ChannelInfo[]}|
{type:'openocd_status';running:boolean;pid?:number;command?:string[]}|{type:'sampling_status';running:boolean;rate?:number}|
{type:'watch_ack';count:number;blocks:number;mmio_blocks:number}|{type:'write_ack';address:string;ok:boolean;readback_value?:number|null;readback_raw?:string}|
{type:'cpu_registers';registers:Config;warning?:string}|{type:'openocd_log';level:string;text:string}|{type:'rtt_text';text:string}|
{type:'elf_symbols';symbols:SymbolNode[];count:number;path:string;sections:{name:string;address:string;size:number;writable:boolean}[]}|
{type:'svd_peripherals';peripherals:SVDPeripheral[];device:string;path:string}|({type:'env_info'}&Env)|
{type:'workspace_saved';name:string;path:string}|{type:'workspace_data';name:string;payload:WorkspaceState}|{type:'error'|'elf_error';message:string;scope?:string})
declare global{interface Window{__onWindowState?:(maximized:boolean)=>void;pywebview?:{api:{start_drag():Promise<boolean>;toggle_maximize():Promise<boolean>;is_maximized():Promise<boolean>;minimize():Promise<void>;close():Promise<void>;pick_elf_file():Promise<string>;pick_svd_file():Promise<string>;save_text_file(name:string,data:string,label?:string):Promise<string>}}}}