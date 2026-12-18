import serial
import time
import sys

def send_frame(ser, frame: str):
    print(f"Send: {frame}")
    ser.write((frame + '\n').encode('utf-8'))
    time.sleep(0.05)
    response = ser.readline().decode('utf-8').strip()
    print(f"Ответ    : {response}\n")

def main():
    if len(sys.argv) < 2:
        print("Usage: python arduino_emulator.py <порт>")
        print("Example: python arduino_emulator.py /dev/pts/3")
        return
    port_name = sys.argv[1]
    try:
        print(f"Open {port_name}...")
        ser = serial.Serial(
            port=port_name,
            baudrate=115200,
            timeout=1
        )

        time.sleep(0.2)
        ready = ser.readline().decode('utf-8').strip()
        print(f"Recieved: '{ready}'\n")
        
        # 1. Валидный кадр (8 светодиодов, красный цвет FF0000)
        send_frame(ser, "F" + "FF0000" * 8)
        
        # 2. Невалидный кадр (не начинается с 'F')
        send_frame(ser, "X" + "FF0000" * 8)
        
        # 3. Невалидный кадр (слишком короткий, только 7 светодиодов)
        send_frame(ser, "F" + "FF0000" * 7)
        
        # 4. Невалидный кадр (не hex-символы, например 'Z')
        send_frame(ser, "F" + "ZZ0000" + "FF0000" * 7)
        
        # 5. Невалидный кадр (переполнение, 9 светодиодов)
        send_frame(ser, "F" + "FF0000" * 9)
        
        ser.close()
            
    except serial.SerialException as e:
        print(f"Connection error: {e}")

if __name__ == "__main__":
    main()