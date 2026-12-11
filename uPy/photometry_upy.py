# Code that runs on the pyboard which handles data acquisition and streaming data to
# the host computer.
# Copyright (c) Thomas Akam 2018-2023.  Licenced under the GNU General Public License v3.

import micropython
import pyb
import gc
from array import array

micropython.alloc_emergency_exception_buf(100)  # Allocate space for error messages raised during interrupt processing.

# Define LED and ADC used for each channel in pulsed acqusition modes.

acquisition_mode_channel_maps = {
    "2EX_1EM_pulsed": {
        "LED": [1, 2],
        "ADC": [1, 1],
    },
    "2EX_2EM_pulsed": {
        "LED": [1, 2],
        "ADC": [1, 2],
    },
    "3EX_2EM_pulsed": {
        "LED": [1, 2, 3],
        "ADC": [1, 2, 1],
    },
}

# Photometry class.


class Photometry:
    def __init__(self, device_config, link_mode="single"):
        if link_mode not in ("single", "leader", "follower"):
            raise ValueError("Invalid link mode.")
        self.config = device_config
        self.ADC1 = pyb.ADC(self.config["pins"]["analog_1"])
        self.ADC2 = pyb.ADC(self.config["pins"]["analog_2"])
        self.LED1 = pyb.DAC(1, bits=12)
        self.LED2 = pyb.DAC(2, bits=12)
        self.LED3 = None
        self.ovs_buffer = array("H", [0] * 64)  # Oversampling buffer
        self.ovs_timer = pyb.Timer(2)  # Oversampling timer.
        self.sampling_timer = pyb.Timer(3)
        self.usb_serial = pyb.USB_VCP()
        self.running = False
        self.unique_id = int.from_bytes(pyb.unique_id(), "little")
        self.set_link_mode(link_mode)

    def set_mode(self, mode):
        # Set the acquisition mode.
        assert mode in ["2EX_2EM_continuous", "2EX_1EM_pulsed", "2EX_2EM_pulsed", "3EX_2EM_pulsed"], "Invalid mode."
        if self.link_mode != "single" and mode not in ["2EX_1EM_pulsed", "2EX_2EM_pulsed"]:
            raise ValueError("Linked acquisition is only supported for 2EX_1EM_pulsed and 2EX_2EM_pulsed modes.")
        self.acquisition_mode = mode
        if mode == "2EX_2EM_continuous":
            self.oversampling_rate = self.config["oversampling_rate"]["continuous"]
            self.DI2 = pyb.Pin(self.config["pins"]["digital_2"], pyb.Pin.IN, pyb.Pin.PULL_DOWN)
            self.n_analog_signals = 2
            self.n_digital_signals = 2
        else:  # Pulsed acquisition mode.
            self.channel_map = acquisition_mode_channel_maps[mode]
            self.oversampling_rate = self.config["oversampling_rate"]["pulsed"]
            if self.acquisition_mode == "3EX_2EM_pulsed":  # Use Digital_2 as LED output.
                self.LED3 = pyb.Pin(self.config["pins"]["digital_2"], pyb.Pin.OUT, pyb.Pin.PULL_DOWN)
                self.DI2 = None
                self.link_out = None
                self.link_interrupt = None
                self.n_analog_signals = 3
                self.n_digital_signals = 1
            else:
                self.LED3 = None
                self.n_analog_signals = 2
                if self.link_mode == "single":  # Use Digital_2 as an input.
                    self.DI2 = pyb.Pin(self.config["pins"]["digital_2"], pyb.Pin.IN, pyb.Pin.PULL_DOWN)
                    self.n_digital_signals = 2
                else:  # Linked acquisition, use Digital_2 for link signals.
                    self.DI2 = None
                    self.n_digital_signals = 1

    def set_link_mode(self, link_mode):
        # Set the link mode for multi-board acquisition.
        self.link_mode = link_mode
        if self.link_mode == "single":  # Standard single board mode, use Digital_2 as an input.
            self.link_out = None
            self.link_interrupt = None
        elif self.link_mode == "leader":  # Use Digital_2 as an output to trigger follower board.
            self.link_out = pyb.Pin(self.config["pins"]["digital_2"], pyb.Pin.OUT, pyb.Pin.PULL_DOWN)
            self.link_out.value(0)
            self.link_interrupt = None
        elif self.link_mode == "follower":  # Use Digital_2 as an interrupt to receive trigger from leader board.
            self.link_interrupt = pyb.ExtInt(
                self.config["pins"]["digital_2"], pyb.ExtInt.IRQ_RISING, pyb.Pin.PULL_DOWN, self.pulsed_ISR
            )
            self.link_interrupt.disable()
            self.link_out = None

    def set_LED_current(self, LED_1_current=None, LED_2_current=None):
        # Set the LED current.
        if LED_1_current is not None:
            if LED_1_current == 0:
                self.LED_1_value = 0
            else:
                self.LED_1_value = int(
                    self.config["LED_calibration"]["slope"] * LED_1_current + self.config["LED_calibration"]["offset"]
                )
            if self.running and (self.acquisition_mode == "2EX_2EM_continuous"):
                self.LED1.write(self.LED_1_value)
        if LED_2_current is not None:
            if LED_2_current == 0:
                self.LED_2_value = 0
            else:
                self.LED_2_value = int(
                    self.config["LED_calibration"]["slope"] * LED_2_current + self.config["LED_calibration"]["offset"]
                )
            if self.running and (self.acquisition_mode == "2EX_2EM_continuous"):
                self.LED2.write(self.LED_2_value)

    @micropython.native
    def LED_on(self, led_n):
        # Turn on specified LED
        if led_n == 1:
            self.LED1.write(self.LED_1_value)
        elif led_n == 2:
            self.LED2.write(self.LED_2_value)
        elif led_n == 3:
            self.LED3.value(1)

    @micropython.native
    def LED_off(self, led_n):
        # Turn off specified LED
        if led_n == 1:
            self.LED1.write(0)
        elif led_n == 2:
            self.LED2.write(0)
        elif led_n == 3:
            self.LED3.value(0)

    @micropython.native
    def read_ADC_to_buffer(self, adc_n):
        # Read specified ADC to oversampling buffer.
        if adc_n == 1:
            self.ADC1.read_timed(self.ovs_buffer, self.ovs_timer)
        elif adc_n == 2:
            self.ADC2.read_timed(self.ovs_buffer, self.ovs_timer)

    @micropython.native
    def get_digital_sig(self, channel_n):
        # Read specified digital signal.
        if channel_n == 0:  # If sync-out is enabled, digital 1 is used for sync pulses.
            return self.sync_pulse_state if self.sync_out else self.DI1.value()
        elif channel_n == 1:  # Digital 2 is reserved in 3EX and linked modes.
            return (
                False if self.acquisition_mode == "3EX_2EM_pulsed" or self.link_mode != "single" else self.DI2.value()
            )
        else:  # Channels >= 2 don't have digital signals.
            return False

    def start(self, sampling_rate, buffer_size, sync_out=False):
        # Start acquisition, stream data to computer, wait for ctrl+c over serial to stop.
        self.buffer_size = buffer_size
        self.sample_buffers = (array("H", [0] * buffer_size), array("H", [0] * buffer_size))
        self.buffer_data_mv = (memoryview(self.sample_buffers[0]), memoryview(self.sample_buffers[1]))
        self.chunk_header = array("H", [0, 0])
        self.channel = 0  # Channel to read next
        self.sample = 0  # Latest data sample
        self.baseline = 0  # Latest baseline sample
        self.dig_sample = False  # Latest digital sample
        self.write_buf = 0  # Buffer to write data to.
        self.send_buf = 1  # Buffer to send data from.
        self.write_ind = 0  # Buffer index to write new data to.
        self.buffer_ready = False  # Set to True when full buffer is ready to send.
        self.chunk_number = 0  # Number of data chunks sent to computer, modulo 2**16.
        self.sync_out = sync_out
        if self.sync_out:  # Digital 1 pin used to output sync pulses.
            self.sync_pin = pyb.Pin(self.config["pins"]["digital_1"], pyb.Pin.OUT, pyb.Pin.PULL_DOWN)
            self.sync_pulse_state = False
            self.sync_counter = 0
            self.sync_next_IPI = 0
            # Compute pulse duration and inter-pulse-intervals in sample.
            self.sync_pulse_dur = int(sampling_rate * self.sync_out["pulse_duration_ms"] / 1000)
            self.sync_min_IPI = int(sampling_rate * self.sync_out["inter_pulse_interval_ms"][0] / 1000)
            self.sync_max_IPI = int(sampling_rate * self.sync_out["inter_pulse_interval_ms"][1] / 1000)
            self.sync_rng_divisor = int((1 << 30) / (self.sync_max_IPI - self.sync_min_IPI))
        else:  # Digital 1 pin used as an input.
            self.DI1 = pyb.Pin(self.config["pins"]["digital_1"], pyb.Pin.IN, pyb.Pin.PULL_DOWN)
        self.running = True
        self.ovs_timer.init(freq=self.oversampling_rate)
        self.usb_serial.setinterrupt(-1)  # Disable serial interrupt.
        gc.collect()
        gc.disable()
        # Configure sampling timers and callbacks.
        if self.acquisition_mode == "2EX_2EM_continuous":
            self.sampling_timer.init(freq=sampling_rate)
            self.sampling_timer.callback(self.continuous_ISR)
            self.LED1.write(self.LED_1_value)
            self.LED2.write(self.LED_2_value)
        elif self.link_mode == "follower":  # Use rising edge interrupt on link_in pin to trigger pulsed_ISR.
            self.link_interrupt.enable()
        else:  # Use sampling timer to trigger pulsed_ISR.
            self.sampling_timer.init(freq=sampling_rate * self.n_analog_signals)
            self.sampling_timer.callback(self.pulsed_ISR)
        # Main loop, wait for stop signal from computer, send data when buffer is full.
        while True:
            if self.buffer_ready:
                self._send_buffer()
            if self.usb_serial.any():
                self.recieved_byte = self.usb_serial.read(1)
                if self.recieved_byte == b"\xff":  # Stop signal.
                    break
                elif self.recieved_byte == b"\xfd":  # Set LED 1 power.
                    self.set_LED_current(LED_1_current=int.from_bytes(self.usb_serial.read(2), "little"))
                elif self.recieved_byte == b"\xfe":  # Set LED 2 power.
                    self.set_LED_current(LED_2_current=int.from_bytes(self.usb_serial.read(2), "little"))
        self.stop()

    def stop(self):
        # Stop aquisition
        if self.link_interrupt is not None:
            self.link_interrupt.disable()
        else:
            self.sampling_timer.deinit()
        self.ovs_timer.deinit()
        self.LED1.write(0)
        self.LED2.write(0)
        if self.LED3 is not None:
            self.LED3.value(0)
        if self.link_out is not None:
            self.link_out.value(0)
        self.running = False
        self.usb_serial.setinterrupt(3)  # Enable serial interrupt.
        gc.enable()

    @micropython.native
    def sync_pulse_update(self):
        # Update state of sync_out pin.
        if self.sync_counter == self.sync_next_IPI:
            self.sync_pin.value(1)
            self.sync_pulse_state = True
            self.sync_counter = 0
            self.sync_next_IPI = self.sync_min_IPI + pyb.rng() // self.sync_rng_divisor
        elif self.sync_counter == self.sync_pulse_dur:
            self.sync_pin.value(0)  # Turn off sync pulse.
            self.sync_pulse_state = False
        self.sync_counter += 1

    @micropython.native
    def continuous_ISR(self, t):
        # Interrupt service routine for 2 color continous acquisition mode.
        if self.sync_out:
            self.sync_pulse_update()
        self.ADC1.read_timed(self.ovs_buffer, self.ovs_timer)  # Read sample of analog 1.
        self.sample = sum(self.ovs_buffer) >> 3
        DI1_value = self.sync_pulse_state if self.sync_out else self.DI1.value()
        self.sample_buffers[self.write_buf][self.write_ind] = (self.sample << 1) | DI1_value
        self.write_ind += 1
        self.ADC2.read_timed(self.ovs_buffer, self.ovs_timer)  # Read sample of analog 2.
        self.sample = sum(self.ovs_buffer) >> 3
        self.sample_buffers[self.write_buf][self.write_ind] = (self.sample << 1) | self.DI2.value()
        # Update write index and switch buffers if full.
        self.write_ind = (self.write_ind + 1) % self.buffer_size
        if self.write_ind == 0:  # Buffer full, switch buffers.
            self.write_buf = 1 - self.write_buf
            self.send_buf = 1 - self.send_buf
            self.buffer_ready = True

    @micropython.native
    def pulsed_ISR(self, t):
        # Interrupt service routine for pulsed acquisition modes, acquires signal for single channel per call.
        if self.link_mode == "leader":
            self.link_out.value(1)
        # Read baseline sample.
        self.read_ADC_to_buffer(self.channel_map["ADC"][self.channel])
        self.baseline = sum(self.ovs_buffer) >> 3
        # Turn on LED
        self.LED_on(self.channel_map["LED"][self.channel])
        # Wait before reading ADC.
        pyb.udelay(300)
        # If sync-out is active set sync pin state.
        if self.sync_out and self.channel == 0:
            self.sync_pulse_update()
        # Read LED-on sample.
        self.read_ADC_to_buffer(self.channel_map["ADC"][self.channel])
        self.sample = sum(self.ovs_buffer) >> 3
        # Get digital signal.
        self.dig_sample = self.get_digital_sig(self.channel)
        # Turn off LED.
        self.LED_off(self.channel_map["LED"][self.channel])
        if self.link_mode == "leader":
            self.link_out.value(0)
        # Store LED-on signal in buffer.
        self.sample_buffers[self.write_buf][self.write_ind] = (self.sample << 1) | self.dig_sample
        # Store baseline in buffer.
        self.sample_buffers[self.write_buf][self.write_ind + 1] = self.baseline << 1
        # Update channel to read next call.
        self.channel = (self.channel + 1) % self.n_analog_signals
        # Update write index and switch buffers if buffer full.
        self.write_ind = (self.write_ind + 2) % self.buffer_size
        if self.write_ind == 0:  # Buffer full, switch buffers.
            self.write_buf = 1 - self.write_buf
            self.send_buf = 1 - self.send_buf
            self.buffer_ready = True

    @micropython.native
    def _send_buffer(self):
        # Send full buffer to host computer. Each chunk of data sent to computer is
        # preceded by a 5 byte header containing the byte b'\x07' indicating the
        # start of a chunk, then the chunk_number and checksum encoded as 2 byte integers.
        self.chunk_number = (self.chunk_number + 1) & 0xFFFF
        self.chunk_header[0] = self.chunk_number
        self.chunk_header[1] = sum(self.buffer_data_mv[self.send_buf]) & 0xFFFF  # Checksum
        self.usb_serial.write(b"\x07")
        self.usb_serial.write(self.chunk_header)
        self.usb_serial.send(self.sample_buffers[self.send_buf])
        self.buffer_ready = False
