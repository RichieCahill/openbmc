// Check that the board's one simulated sensor requires no hardware FRU.
#include "probe_lexer.hpp"

#include <nlohmann/json.hpp>

#include <fstream>
#include <string>

int main(int argc, char** argv)
{
    if (argc != 2)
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
    if (config.at("Type") != "Board" || entries.size() != 1)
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
