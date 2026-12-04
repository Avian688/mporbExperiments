package mporbexperiments.pathavailability;

import leosatellites.base.GroundStationPPP;
import leosatellites.base.LaserSatellitePPP;
import leosatellites.base.UserTerminal;
import leosatellites.common.LeoChannelConstructor;
import leosatellites.networklayer.configurator.ipv4.LeoIpv4NetworkConfigurator;

simple PathAvailabilityConfigurator extends LeoIpv4NetworkConfigurator
{
    parameters:
        @class(PathAvailabilityConfigurator);
        string pairFile;
        string sampleFile;
        string attachmentFile;
        double sampleInterval @unit(s) = default(1s);
        double sampleOffset @unit(s) = default(0.2s);
}

network PathAvailabilityNetwork
{
    parameters:
        int numOfSats = default(1584);
        int numOfGS = default(100);
        int numOfClients = 0;
        int numOfUserTerminals = default(100);
        double incl = default(53);
        double alt = default(550);
        int satsPerPlane = default(22);
        int numOfPlanes = default(72);
        bool enableInterSatelliteLinks = default(true);
        @display("bgb=2160,1080");
    submodules:
        configurator: PathAvailabilityConfigurator;
        satellite[numOfSats]: LaserSatellitePPP {
            NoradModule.satPerPlane = parent.satsPerPlane;
            NoradModule.planes = parent.numOfPlanes;
        }
        groundStation[numOfGS]: GroundStationPPP;
        channelConstructor: LeoChannelConstructor {
            handoverOracleModule = "";
        }
        userTerminal[numOfUserTerminals]: UserTerminal;
    connections allowunconnected:
}
