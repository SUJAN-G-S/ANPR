from flaskapplication.app import ParkingApp

if __name__ == "__main__":
    app = ParkingApp(start_camera=True)
    app.run()
