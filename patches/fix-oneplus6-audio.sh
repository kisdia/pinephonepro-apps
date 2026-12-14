#!/usr/bin/env bash
# ==============================================================================
# OnePlus 6 (enchilada / sdm845) Audio Speaker Restore for Linux 6.12.117+
#
# On Mobian kernel 6.12.117-1, Qualcomm Q6AFE returns error -22 (DSP error 9)
# when enabling SLIMBUS_1_TX (Top Mic / hw:0,3) and SLIMBUS_2_TX (Headset Mic /
# hw:0,5). Because PipeWire's ALSA UCM prober checks every device in HiFi.conf,
# those two failures cause PipeWire to discard the entire HiFi profile and fall
# back to "Voice Call" (Earpiece only, no loudspeaker).
#
# This script backs up /usr/share/alsa/ucm2/OnePlus/enchilada/HiFi.conf and
# writes a working HiFi.conf with Speaker (hw:0,2), Headphones (hw:0,4), and
# Bottom Microphone (hw:0,1) so loudspeaker audio works reliably.
# ==============================================================================
set -euo pipefail

UCM="/usr/share/alsa/ucm2/OnePlus/enchilada/HiFi.conf"
BACKUP="${UCM}.mobian-orig"

if [ ! -f "$UCM" ]; then
  echo "[INFO] OnePlus 6 UCM file not present ($UCM); skipping."
  exit 0
fi

if [ ! -f "$BACKUP" ]; then
  cp -a "$UCM" "$BACKUP"
  echo "[INFO] Backed up original UCM to $BACKUP"
fi

cat > "$UCM" << 'EOF'
# HiFi use case configuration for OnePlus 6 (enchilada).
# Adapted for kernel 6.12.117-1 where SLIMBUS_1_TX (Mic2) and SLIMBUS_2_TX (Headset)
# fail Q6AFE port enable (-22), which otherwise causes PipeWire to reject the entire HiFi profile.
# Original saved at /usr/share/alsa/ucm2/OnePlus/enchilada/HiFi.conf.mobian-orig

SectionVerb {
	EnableSequence [
		cset "name='MultiMedia2 Mixer SLIMBUS_0_TX' 1"
		cset "name='QUAT_MI2S_RX Audio Mixer MultiMedia3' 1"
		cset "name='SLIMBUS_1_RX Audio Mixer MultiMedia5' 1"

		# Q6Voice Routes for Call Audio Setup
		cset "name='SLIMBUS_0_RX Voice Mixer VoiceMMode1' 1"
		cset "name='VoiceMMode1 Capture Mixer SLIMBUS_0_TX' 1"

		# Headphones
		cset "name='SLIM RX2 MUX' AIF2_PB"
		cset "name='SLIM RX3 MUX' AIF2_PB"
		cset "name='RX INT1 DEM MUX' CLSH_DSM_OUT"
		cset "name='RX INT2 DEM MUX' CLSH_DSM_OUT"

		# Bottom Mic
		cset "name='AIF1_CAP Mixer SLIM TX7' 1"
		cset "name='CDC_IF TX7 MUX' DEC7"
		cset "name='AMIC4_5 SEL' AMIC4"
	]

	DisableSequence [
		cset "name='MultiMedia2 Mixer SLIMBUS_0_TX' 0"
		cset "name='QUAT_MI2S_RX Audio Mixer MultiMedia3' 0"
		cset "name='SLIMBUS_1_RX Audio Mixer MultiMedia5' 0"

		cset "name='CDC_IF TX7 MUX' ZERO"
	]

	Value {
		TQ "HiFi"
	}
}

SectionDevice."Mic1" {
	Comment "Bottom Microphone"

	EnableSequence [
		cset "name='ADC MUX7' AMIC"
		cset "name='AMIC MUX7' ADC4"
	]

	DisableSequence [
		cset "name='ADC MUX7' ZERO"
		cset "name='AMIC MUX7' ZERO"
	]

	Value {
		CapturePriority 200
		CapturePCM "hw:${CardId},1" # MultiMedia2
		CaptureMixerElem "ADC4"
		CaptureVolume "ADC4 Volume"
	}
}

SectionDevice."Speaker" {
	Comment "Speaker"

	EnableSequence [
		cset "name='Amp DSP Switch' 1"
	]

	DisableSequence [
		cset "name='Amp DSP Switch' 0"
	]

	Value {
		PlaybackPriority 200
		PlaybackPCM "hw:${CardId},2" # MultiMedia3
	}
}

SectionDevice."Headphones" {
	Comment "Headphones"

	EnableSequence [
		cset "name='COMP1 Switch' 1"
		cset "name='COMP2 Switch' 1"
		cset "name='RX INT1_1 MIX1 INP0' RX2"
		cset "name='RX INT2_1 MIX1 INP0' RX3"
	]

	DisableSequence [
		cset "name='COMP1 Switch' 0"
		cset "name='COMP2 Switch' 0"
		cset "name='RX INT1_1 MIX1 INP0' ZERO"
		cset "name='RX INT2_1 MIX1 INP0' ZERO"
	]

	Value {
		PlaybackPriority 30
		PlaybackPCM "hw:${CardId},4" # MultiMedia5
		PlaybackMixer "default:${CardId}"
		JackControl "Headphone Jack"
	}
}
EOF

echo "[OK] Updated $UCM for OnePlus 6 Speaker/Headphones/Mic1 HiFi profile."
echo "     Restart PipeWire as your user: systemctl --user restart pipewire pipewire-pulse wireplumber"
