#!/usr/bin/env python3
"""Check the playback-reliability patches 0055-0078 in a patched VLC tree.

Each guard is one connected code fragment and is mutation-checked, so a patch
that is dropped, reverted or only partly applied cannot pass silently.
"""
import re
import sys
from pathlib import Path

CHECKS = (
    ('src/clock/clock.c', '0055 resume shifts every clock context',
     r'vlc_list_foreach\(ctx, &main_clock->prev_contexts, node\)\s*context_resume\(ctx, delay\);\s*'
     r'context_resume\(main_clock->context, delay\);'),
    ('src/clock/clock.c', '0055 resume shifts the last conversion of each clock',
     r'if \(clock->last_conversion != VLC_TICK_INVALID\)\s*clock->last_conversion \+= delay;'),
    ('src/input/es_out.c', '0055 the main clock resumes before the input clock',
     r'vlc_clock_main_ChangePause\(pgrm->clocks\.main, i_date, b_paused\);\s*'
     r'vlc_clock_main_Unlock\(pgrm->clocks\.main\);\s*if \(!b_paused\)\s*'
     r'input_clock_ChangePause\(pgrm->p_input_clock, b_paused, i_date\);'),
    ('modules/video_output/apple/VLCSampleBufferDisplay.m', '0056 queued presentation time is tracked',
     r'rendererQueuedHostTime =\s*fmax\(rendererQueuedHostTime, CMTimeGetSeconds\(pts\)\);'),
    ('modules/video_output/apple/VLCSampleBufferDisplay.m', '0056 render preflight flushes a stalled queue',
     r'if \(!\[sys acceptsPictureLocked:renderer hostTime:hostTime\]\)\s*return -EAGAIN;'),
    ('src/input/resource.c', '0057 a free vout of another drawable is recreated',
     r'p_resource->vout_rsc_free->drawable !=\s*var_InheritAddress\(p_resource->p_parent, "drawable-nsobject"\) \)\s*'
     r'\{\s*msg_Dbg\([^;]*\);\s*DestroyVout\(p_resource\);'),
    ('modules/codec/videotoolbox/decoder.c', '0058 avcC without parameter sets is not trusted',
     r'if \(h264ctx->b_extra_has_config && h264ctx->hh\.i_input_nal_length_size\)'),
    ('modules/codec/videotoolbox/decoder.c', '0058 hvcC without parameter sets is not trusted',
     r'if \(hevcctx->b_extra_has_config && hevcctx->hh\.i_input_nal_length_size\)'),
    ('modules/demux/subtitle.c', '0059 SRT arrows accept surrounding tabs',
     r'const char \*delimiter = strstr\(s, "-->"\);'),
    ('src/video_output/vout_subpictures.c', '0060 SPU cache keys on original parameters',
     r'pos->key\.original_width == subpic->i_original_picture_width &&'),
    ('modules/demux/mp4/mp4.c', '0061 finished MP4 tracks can be deselected',
     r'bool b = true;\s*if\( !tk->b_ok \|\| MP4_isMetadata\( tk \) \)\s*\{\s*continue;'),
    ('modules/demux/adaptive/PlaylistManager.cpp', '0063 a discontinuity drains before its PCR reset',
     r'demux\.discontinuity_draining =\s*es_out_Control\(p_demux->out, ES_OUT_DRAIN\) == VLC_SUCCESS;\s*'
     r'if\(!demux\.discontinuity_draining\)\s*es_out_Control\(p_demux->out, ES_OUT_RESET_PCR\);'),
    ('modules/demux/adaptive/PlaylistManager.cpp', '0063 the deferred PCR reset waits for an empty output',
     r'es_out_Control\(p_demux->out, ES_OUT_IS_EMPTY, &b_empty\);\s*if\(!b_empty\)\s*\{[^}]*\}\s*'
     r'demux\.discontinuity_draining = false;\s*es_out_Control\(p_demux->out, ES_OUT_RESET_PCR\);'),
    ('modules/demux/adaptive/Streams.cpp',
     '0063 a new sequence gets its own synchronization reference; 0070 only on self-anchoring streams',
     r'fakeEsOut\(\)->setSegmentStartTimes\(currentTimeContext\);\s*if\(contiguous\)\s*'
     r'fakeEsOut\(\)->setSynchronizationReference\(\s*SynchronizationReference\(currentSequence, Times\(\)\)\);'),
    ('modules/audio_output/apple/coreaudio_common.c', '0064 timing is reported every 100 ms',
     r'#define TIMING_REPORT_DELAY_TICKS VLC_TICK_FROM_MS\(100\)'),
    ('src/audio_output/dec.c', '0062 stream delay uses the output position at rate != 1',
     r'clock_audio_ts = rate_audio_ts \+ \(system_ts - rate_system_ts\)\s*\* stream->timing\.rate;'),
    ('src/player/player.c', '0065 a recorded failure is an error only once it is terminal',
     r'return input && input->error_reported \? input->error\s*: VLC_PLAYER_ERROR_NONE;'),
    ('src/player/input.c', '0065 only an input that presented nothing fails at its end',
     r'if \(!input->error_reported\s*&& !atomic_load_explicit\(&input->presented,\s*memory_order_relaxed\)\)'),
    ('src/player/input.c', '0065 an input that exposed no stream fails as a demux failure',
     r'if \(error == VLC_PLAYER_ERROR_NONE && !input->has_content\)\s*error = VLC_PLAYER_ERROR_DEMUX;'),
    ('src/player/input.c', '0065 the stopping reason follows the reported error',
     r'input->stopping_reason = input->error_reported\s*\? VLC_PLAYER_MEDIA_STOPPING_ERROR\s*'
     r': VLC_PLAYER_MEDIA_STOPPING_EOS;'),
    ('src/player/player.c', '0066 a paused time read reports the pending seek target',
     r'vlc_player_input_GetTime\(\s*input, input->state == VLC_PLAYER_STATE_PAUSED, vlc_tick_now\(\)\);'),
    ('src/video_output/video_output.c', '0066 only the first paused render after a flush is a forced point',
     r'\|\| \(sys->pause\.is_on && sys->paused_point_pending\)\)\s*system_now = VLC_TICK_MAX;'),
    ('src/clock/clock.c', '0066 a forced-point marker is never used as a date',
     r'if \(unlikely\(now == VLC_TICK_MAX\) && !main_clock->paused\)\s*now = vlc_tick_now\(\);'),
    ('modules/video_output/vmem.c', '0067 the extended output accepts the nearest pixel',
     r'return 2 \* width_error <= \(source_num > source_den \? source_num : source_den\);'),
    ('modules/video_output/vmem.c', '0067 aspect and crop changes never ask for a picture reset',
     r'case VOUT_DISPLAY_CHANGE_SOURCE_ASPECT:\s*case VOUT_DISPLAY_CHANGE_SOURCE_CROP:\s*'
     r'case VOUT_DISPLAY_CHANGE_SOURCE_PLACE:\s*return VLC_SUCCESS;'),
    ('src/input/input.c', '0068 a frame demand is honoured only while paused',
     r'priv->next_frame_need_data = param\.val\.b_bool\s*&& priv->i_state == PAUSE_S;'),
    ('src/video_output/video_output.c', '0069 a display restart keeps the rate',
     r'sys->rate = restarting \? restart_rate : 1\.f;'),
    ('src/video_output/video_output.c', '0069 a display restart keeps the pause',
     r'if \(restarting && restart_paused\)\s*\{\s*sys->pause\.is_on = true;'),
    ('modules/video_output/apple/VLCSampleBufferDisplay.m', '0071 each prepare drains an autorelease pool',
     r'const vlc_render_subpicture \*subpicture, vlc_tick_t date\)\s*\{\s*@autoreleasepool \{\s*PrepareDisplay\(vd\);'),
    ('modules/audio_output/apple/auhal.c', '0072 close drains the listener gate first',
     r'static void Close\(vlc_object_t \*obj\)\s*\{\s*audio_output_t \*p_aout = \(audio_output_t \*\)obj;\s*'
     r'aout_sys_t \*p_sys = p_aout->sys;\s*ListenerGateClose\(p_sys->listener_gate\);'),
    ('modules/audio_output/apple/auhal.c', '0072 the gate waits for listener calls in flight',
     r'gate->aout = NULL;\s*while \(gate->active > 0\)\s*vlc_cond_wait\(&gate->idle, &gate->lock\);'),
    ('modules/audio_output/apple/auhal.c', '0072 a stream is registered once',
     r'if \(b_listened\)\s*continue;'),
    ('modules/audio_output/apple/auhal.c', '0072 the streams listener enters through the gate',
     r'audio_output_t \*p_aout = ListenerBegin\(inClientData\);\s*if \(p_aout == NULL\)\s*return noErr;\s*'
     r'OSStatus status = StreamsChangedHandler\('),
    ('modules/audio_output/apple/auhal.c', '0072 close removes the registered streams',
     r'UnregisterStreamsListeners\(p_aout\);\s*CFRelease\(p_sys->device_list\);'),
    ('modules/codec/avcodec/audio.c', '0073 extraction is rebuilt for each layout',
     r'p_sys->b_extract = false;\s*p_sys->i_extraction_src_channels = 0;\s*uint32_t \*pi_order_src = NULL;'),
    ('modules/codec/avcodec/audio.c', '0073 a short frame is dropped',
     r'if\( i_src_channels <= 0 \|\| i_frame_channels < i_src_channels \)\s*\{[^}]*av_frame_free\( &frame \);\s*return NULL;'),
    ('modules/codec/avcodec/audio.c', '0073 extraction reads every source channel',
     r'aout_ChannelExtract\( p_buffer->p_buffer,\s*p_dec->fmt_out\.audio\.i_channels,\s*p_block->p_buffer, i_block_channels,'),
    ('modules/audio_filter/channel_mixer/trivial.c', '0073 a short block is dropped before extraction',
     r'if\( p_in_buf->i_buffer < i_in_size \)\s*\{[^}]*block_Release\( p_in_buf \);\s*return NULL;'),
    ('modules/demux/mkv/matroska_segment_parse.cpp', '0074 a display aspect ratio becomes its sample aspect ratio',
     r'case 3:\s*vlc_ureduce\( &tk->fmt\.video\.i_sar_den, &tk->fmt\.video\.i_sar_num,\s*'
     r'i_display_height \* tk->fmt\.video\.i_visible_width,'),
    ('extras/package/apple/build.conf', '0075 zvbi is not built as a contrib',
     r'--disable-iconv\s*--disable-zvbi\s*--disable-kate'),
    ('extras/package/apple/build.conf', '0075 configure neither detects zvbi nor drops telx',
     r'--disable-mad\s*--disable-zvbi\s*--enable-telx\s*\)'),
    ('src/input/decoder.c', '0076 a drain overtaken by a flush stays pending',
     r'DecoderThread_ProcessInput\( p_owner, frame \);\s*'
     r'if\( p_owner->b_draining && frame == NULL && !p_owner->flushing \)\s*\{\s*p_owner->b_draining = false;'),
    ('modules/access/http/access.c', '0077 the first address survives a redirection',
     r'var_Create\(access, "http-origin", VLC_VAR_STRING\);\s*'
     r'var_SetString\(access, "http-origin", access->psz_url\);'),
    ('modules/access/http/access.c', '0077 a silent call is interrupted at its deadline',
     r'else if \(vlc_tick_now\(\) >= sys->deadline\)\s*\{\s*sys->expired = true;\s*sys->armed = false;\s*'
     r'vlc_interrupt_kill\(sys->intr\);'),
    ('modules/access/http/access.c', '0077 a body read is bounded by the stall timeout and the recovery budget',
     r'timeout = FileBound\(sys, timeout\);\s*bool stalled;\s*'
     r'block_t \*block = GuardedRead\(sys, timeout, &stalled\);'),
    ('modules/access/http/access.c', '0077 a recovery request never outlasts the recovery budget',
     r'if \(GuardedSeek\(sys, res, pos, FileBound\(sys, timeout\), &stalled\)\)'),
    ('modules/access/http/access.c', '0077 the address in use is asked again in every round',
     r'bool rerouted = false;\s*struct vlc_http_resource \*res =\s*'
     r'FileOpenAt\(access, sys->url, pos, timeout, &mgr, &url, &status\);'),
    ('modules/access/http/access.c', '0077 every request target gets its own connection manager',
     r'struct vlc_http_mgr \*mgr = vlc_http_mgr_create\(VLC_OBJECT\(access\),\s*sys->jar\);\s*'
     r'if \(unlikely\(mgr == NULL\)\)\s*break;\s*'
     r'struct vlc_http_resource \*res =\s*vlc_http_file_create\(mgr, cur, sys->ua, sys->referer\);'),
    ('modules/access/http/access.c', '0077 a transfer is re-established through the first address',
     r'if \(res == NULL && sys->origin != NULL && !vlc_killed\(\)\)\s*\{\s*'
     r'res = FileOpenAt\(access, sys->origin, pos, timeout, &mgr, &url,\s*&status\);'),
    ('modules/access/http/access.c', '0077 a body that ends early is not the end of the resource',
     r'if \(!error && \(sys->size == UINT64_MAX \|\| sys->offset >= sys->size\s*'
     r'\|\| vlc_http_res_get_status\(sys->resource\) == 416\)\)\s*break;'),
    ('modules/access/http/access.c', '0077 an access that gives up says so',
     r'sys->failed = true;\s*var_SetBool\(access, "access-failed", true\);'),
    ('src/input/access.c', '0078 the failure of the access is read through the stream chain',
     r'bool stream_AccessFailed\(stream_t \*s\)\s*\{\s*while \(s->s != NULL\)\s*s = s->s;\s*'
     r'if \(s->pf_control == AStreamControl\)\s*s = s->p_sys;\s*return var_GetBool\(s, "access-failed"\);'),
    ('src/input/input.c', '0078 a failed source ends in an error once its data was played',
     r'if\( !eof_signaled && InputSourceFailed\( p_input \) \)\s*\{\s*msg_Err\([^;]*\);\s*'
     r'input_SendEventFailure\( p_input,\s*VLC_INPUT_FAILURE_SOURCE \);\s*'
     r'input_ChangeState\( p_input, ERROR_S, VLC_TICK_INVALID \);\s*break;'),
    ('src/input/input.c', '0078 the media that reached its length ended',
     r'if\( !stream_AccessFailed\( p_demux \) \)\s*return false;'),
    ('src/input/input.c', '0078 a demux error over a failed access is a source failure',
     r'p_input, p_demux->s == NULL \|\| stream_AccessFailed\( p_demux \)\s*'
     r'\? VLC_INPUT_FAILURE_SOURCE\s*: VLC_INPUT_FAILURE_DEMUX\);'),
)


def check(sources):
    for path, label, pattern in CHECKS:
        count = len(tuple(re.finditer(pattern, sources[path])))
        if count != 1:
            raise ValueError(f'{label}: expected one connected code fragment, found {count}')


def main():
    root = Path(sys.argv[1])
    sources = {path: re.sub(r'/\*.*?\*/|//[^\n]*', '', (root / path).read_text(), flags=re.S)
               for path, _, _ in CHECKS}
    check(sources)
    for path, label, pattern in CHECKS:
        mutated = dict(sources)
        mutated[path] = re.sub(pattern, '', mutated[path], count=1)
        try:
            check(mutated)
        except ValueError:
            continue
        raise ValueError(f'mutation escaped: {label}')
    print(f'PASS playback reliability source contract ({len(CHECKS)} guards and mutations)')


if __name__ == '__main__':
    main()
