## Architecture summary

- The hardware for each setup consist of an acquisition board, which is controlled by a pyboard microcontroller running Micropython, connected to the computer.  Each acquisition board is represented by an `Acquisition_board` class defined in *GUI/acquisition_board.py*.  

- The Micropython firmware that is uploaded to the pyboard is defined in *uPy/photometry_upy.py*.
- Setups are represented in the GUI's acquisition tab by the `Setupbox` widget defined in *GUI/acquisition_tab.py*.  This widget provides controls for configuring acquisition parameters and other interactions with the board (connecting/disconnecting, starting/stopping acquisition and recording).
- Further configuration settings for each setup are specified in the `Setups_tab` defined in *GUI\setups_tab.py*.  Each setup is represented by one row in the setups table, using a `Setup` class to implement the row functionality.