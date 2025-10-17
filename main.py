import asyncio
import datetime

from aiotractive import Tractive

async def main():
  async with Tractive("vadikas@gmail.com", "abanamat1234") as client:

    trackers = await client.trackers()
    tracker = trackers[0]
    print(trackers[0],trackers[1] )

    # Or

    # tracker = client.tracker("TRACKER_ID")

    # Retrieve details
    print (await tracker.details())  # Includes device capabilities, battery status(not level), charging state and so on

    print(await tracker.hw_info())  # Includes battery level, firmware version, model and so on

    # Retrieve current location
    print (await tracker.pos_report())  # Includes coordinates, latitude, speed and so on
    # Retrieve hardware info

    objects = await client.trackable_objects()

    object = objects[0]

    # Retrieve details
    print(await object.details())  # Includes pet's name, pet's tracker id and so on

    async for event in client.events():
      print(event)
    pass

if __name__ == "__main__":
  asyncio.run(main())
