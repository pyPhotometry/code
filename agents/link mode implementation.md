# Implementing linked acquisition mode

## Aim

Currently each hardware setup acquires data independently, such that the acquisition cycle of LED on/off events and sample reads in not synchronised between setups.  For some applications it would be useful to synchronise the acquisition cycle between boards, this doc outlines the steps needed to implement this.  

# Implementation

- Each acquisition board is to have a new attribute called `link_mode` which can take one of 3 possible values `["single", "leader", "follower"]`.  This is specified in the setups_table of the setups tab and defaults to "single".  This mode is passed to the `Acquisition_board` class when it is instantiated and passed on to the `Photometry` class defined in *photometry_upy.py* where it sets an attribute of the class instance.
- The `link_mode` attribute of the `Photometry` class determines the following aspects of its behaviour:
  - Link mode only has effects in the pulsed but not continuous acquisition modes.
  - If link mode is "single" behaviour is the same as in the current implementation.
  - If link mode is "leader":
    -  the digital_2 pin is instantiated as a digital output, instantiated as an attribute called link_out.
    - In the pulsed _ISR mode the link_out pin state is set high at the start of each function call, and then set low when the LED is turned off.
  - If link mode is "follower":
    -  the digital_2 pin is instantiated as a digital input called link_in. 
    - In the `start` method, instead of initialising the sampling_timer and setting its callback to `self.pulsed_ISR`, the link_in pin is configured as a hardware interrupt with the pulsed_ISR called on rising edges.

## Compatibility

- Existing saved setup configurations without a `link_mode` use `"single"`.
- Linked modes are rejected with `3EX_2EM_pulsed`, because digital_2 is used as the LED 3 output in that mode.
- In continuous acquisition, digital_2 remains a digital input and sampling continues to use the sampling timer.
- The follower interrupt is disabled on stop, and the leader output is driven low on stop.



### Notes

- Logic for checking acqusition mode and link mode are compatible is currently not watertight.