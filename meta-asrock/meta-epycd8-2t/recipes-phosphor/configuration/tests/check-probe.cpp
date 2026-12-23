// Both profiles must probe without a hardware FRU.
#include "probe_lexer.hpp"

#include <nlohmann/json.hpp>

#include <array>
#include <fstream>
#include <map>
#include <string>
#include <string_view>

using nlohmann::json;

// Check the links between sensor records, which the per-record schema cannot.
static bool checkFull(const json& entries)
{
    std::map<std::string, json> byName;
    for (const auto& entry : entries)
    {
        if (!byName.emplace(entry.at("Name").get<std::string>(), entry).second)
        {
            return false;
        }
    }

    const auto& zone = byName.at("Zone0");
    const auto& pid = byName.at("Fan Control");
    if (zone.at("Type") != "Pid.Zone" || zone.at("FailSafePercent") != 100 ||
        zone.at("MinThermalOutput") != 100 || pid.at("Type") != "Pid" ||
        pid.at("Class") != "fan" || pid.at("Zones") != json::array({"Zone0"}) ||
        pid.at("OutLimitMin") != 100 || pid.at("OutLimitMax") != 100)
    {
        return false;
    }
    constexpr std::array fans{"CPU1_FAN1", "REAR_FAN1", "REAR_FAN2",
                              "FRNT_FAN1"};
    if (pid.at("Inputs").size() != fans.size() ||
        pid.at("Outputs").size() != fans.size())
    {
        return false;
    }
    for (size_t i = 0; i < fans.size(); ++i)
    {
        const std::string name = fans[i];
        const auto& tach = byName.at(name);
        const auto& second = byName.at(name + "_2");
        const auto& connector = tach.at("Connector");
        const auto& alarm = tach.at("Thresholds").at(0);
        if (tach.at("Type") != "AspeedFan" || tach.at("Index") != i ||
            tach.at("PowerState") != "Always" ||
            alarm.at("Direction") != "less than" || alarm.at("Value") != 100 ||
            alarm.at("Severity") != 1 ||
            second.at("Type") != "AspeedFan" || second.at("Index") != i + 8 ||
            second.contains("Connector") || second.contains("Thresholds") ||
            connector.at("Pwm") != i ||
            connector.at("Tachs") != json::array({i, i + 8}) ||
            connector.at("PwmName") != "PWM" + std::to_string(i) ||
            pid.at("Inputs").at(i) != name ||
            pid.at("Outputs").at(i) != connector.at("PwmName"))
        {
            return false;
        }
    }
    constexpr std::array pins{0, 1, 2, 3, 4, 5, 11, 12, 13, 14};
    for (size_t i = 0; i < pins.size(); ++i)
    {
        const auto& adc = byName.at("ADC" + std::to_string(pins[i]) + "_Input");
        if (adc.at("Type") != "ADC" || adc.at("Index") != i ||
            adc.at("ScaleFactor") != 1.0)
        {
            return false;
        }
    }
    const auto& nct = byName.at("NCT6779_SYSTIN");
    // Every key must exist up to Name12 or hwmon stops before the CPU.
    for (size_t i = 1; i <= 12; ++i)
    {
        if (!nct.contains("Name" + std::to_string(i)))
        {
            return false;
        }
    }
    return entries.size() == 4 + 2 * fans.size() + pins.size() &&
           nct.at("Type") == "NCT6779" && nct.at("Bus") == 1 &&
           nct.at("Address") == "0x2d" && nct.at("Name4") == "MB_Temp" &&
           nct.at("Name12") == "CPU_Temp" &&
           nct.at("Labels") ==
               json::array({"SYSTIN", "AUXTIN0", "AUXTIN2", "TSI0_TEMP"});
}

int main(int argc, char** argv)
{
    const bool full = argc == 3 && std::string_view(argv[2]) == "--full";
    if (argc != 2 && !full)
    {
        return 2;
    }
    const auto config = nlohmann::json::parse(std::ifstream(argv[1]));
    const auto tokens =
        probe::lexProbe(config.at("Probe").get<std::string>());
    if (!tokens || tokens->size() != 1 ||
        tokens->front().type != probe::TokenType::boolTrue ||
        tokens->front().dbus)
    {
        return 1;
    }
    const auto& entries = config.at("Exposes");
    if (config.at("Type") != "Board" ||
        (full ? !checkFull(entries) : entries.size() != 1))
    {
        return 1;
    }
    const auto& sensor = entries.at(0);
    return sensor.at("Bus") == 7 && sensor.at("Address") == "0x4d" &&
                   sensor.at("PowerState") == "Always" &&
                   sensor.at("Type") == "LM75A" &&
                   sensor.at("Name") == "QEMU_TMP105"
               ? 0
               : 1;
}
