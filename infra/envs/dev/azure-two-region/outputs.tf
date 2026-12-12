# Consumed by the operator scripts (state/pathwatch-outputs.json, outside git). Evidence never
# copies these addresses; lab/tworegion/scrub.py replaces them with <vm-a>/<vm-b> placeholders.
output "site_a" {
  value = {
    location       = module.site_a.location
    vm_name        = module.site_a.vm_name
    vm_size        = module.site_a.vm_size
    admin_username = module.site_a.admin_username
    public_ips     = [azurerm_public_ip.peer_a["1"].ip_address, azurerm_public_ip.peer_a["2"].ip_address]
    private_ips    = module.site_a.private_ips
    gateway        = module.site_a.subnet_gateway
    prefix_length  = module.site_a.subnet_prefix_length
  }
}
output "site_b" {
  value = {
    location       = module.site_b.location
    vm_name        = module.site_b.vm_name
    vm_size        = module.site_b.vm_size
    admin_username = module.site_b.admin_username
    public_ips     = [azurerm_public_ip.peer_b["1"].ip_address, azurerm_public_ip.peer_b["2"].ip_address]
    private_ips    = module.site_b.private_ips
    gateway        = module.site_b.subnet_gateway
    prefix_length  = module.site_b.subnet_prefix_length
  }
}
