import serial
import sys

FRAME_LENGTH = 49  # 1 ('F') + 8 * 6

def is_valid_frame(line: str) -> bool:
    if len(line) != FRAME_LENGTH:
        return False
    if line[0] != 'F':
        return False
    try:
        int(line[1:], 16)
        return True
    except ValueError:
        return False

def main():
    if len(sys.argv) < 2:
        print("Usage: python arduino_emulator.py <порт>")
        print("Example: python arduino_emulator.py /dev/pts/3")
        return

    port_name = sys.argv[1]
    
    try:
        ser = serial.Serial(
            port=port_name,
            baudrate=115200,
            timeout=0.1
        )
        
        print("=" * 50)
        print("Running")
        print(f" Connected to: {port_name}")
        print("=" * 50)

        # Отправляем READY
        ser.write(b"READY\n")
        print("Send: READY")

        buffer = ""
        while True:
            char_bytes = ser.read(1)
            
            if not char_bytes:
                continue
            
            char = char_bytes.decode('utf-8', errors='ignore')
            
            if char == '\r':
                continue
            
            if char == '\n':
                if is_valid_frame(buffer):
                    ser.write(b"OK\n")
                else:
                    ser.write(b"ERR\n")
                buffer = ""
            else:
                if len(buffer) < FRAME_LENGTH:
                    buffer += char
                else:
                    buffer += char
                    
    except serial.SerialException as e:
        print(f"Couldn't open {port_name}: {e}")
    except KeyboardInterrupt:
        print("\nStopped.")
        if 'ser' in locals():
            ser.close()

if __name__ == "__main__":
    main()